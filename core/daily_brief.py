"""每日盘面汇总：手写笔记 → 解析品种/方向/形态 → 14:45 后对照告警。

示例输入：
  菜粕看跌，头肩顶
  棉花看跌，头肩顶，重点
  PVC，PTA看跌，头肩顶形成中
  硅铁看涨，日线头肩底
  燃油看涨，2小时头肩底
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config.settings import PROJECT_ROOT
from core.alert_store import list_alerts
from utils.symbols import PRODUCT_NAMES, _product_code_from_symbol, get_display_name

SHANGHAI = ZoneInfo("Asia/Shanghai")
_LOCK = threading.Lock()
_STORE_PATH = PROJECT_ROOT / "data" / "daily_brief.json"

# 14:45 起才做正式对照（日盘尾盘窗口）
MATCH_AFTER = time(14, 45)

# 中文名 / 口语别名 → 产品码（小写或 CZCE 大写原样）
_ALIASES: dict[str, str] = {
    "燃油": "fu",
    "燃料油": "fu",
    "低硫燃油": "lu",
    "低硫": "lu",
    "菜粕": "RM",
    "菜籽粕": "RM",
    "棉花": "CF",
    "焦煤": "jm",
    "焦炭": "j",
    "玻璃": "FG",
    "硅铁": "SF",
    "锰硅": "SM",
    "棕榈油": "p",
    "棕榈": "p",
    "PVC": "v",
    "pta": "TA",
    "PTA": "TA",
    "甲醇": "MA",
    "纯碱": "SA",
    "螺纹": "rb",
    "螺纹钢": "rb",
    "热卷": "hc",
    "铁矿": "i",
    "铁矿石": "i",
    "豆粕": "m",
    "豆油": "y",
    "原油": "sc",
    "白银": "ag",
    "黄金": "au",
    "乙二醇": "eg",
    "苯乙烯": "eb",
    "塑料": "l",
    "聚丙烯": "pp",
    "烧碱": "SH",
    "短纤": "PF",
    "尿素": "UR",
    "白糖": "SR",
    "菜油": "OI",
    "花生": "PK",
    "苹果": "AP",
    "红枣": "CJ",
    "生猪": "lh",
    "鸡蛋": "jd",
    "工业硅": "si",
    "碳酸锂": "lc",
    "多晶硅": "ps",
}

_DURATION_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"日线|日K|1日|一天"), "1d"),
    (re.compile(r"周线|1周"), "1w"),
    (re.compile(r"4\s*小时|4h", re.I), "4h"),
    (re.compile(r"3\s*小时|3h", re.I), "3h"),
    (re.compile(r"2\s*小时|2h", re.I), "2h"),
    (re.compile(r"1\s*小时|小时线|1h", re.I), "1h"),
    (re.compile(r"30\s*分钟|30m", re.I), "30m"),
    (re.compile(r"15\s*分钟|15m", re.I), "15m"),
    (re.compile(r"5\s*分钟|5m", re.I), "5m"),
]


@dataclass
class BriefItem:
    raw: str
    names: list[str]
    product_codes: list[str]
    direction: str  # up / down / unknown
    direction_text: str
    pattern: str  # head_top / head_bottom / triple_top / triple_bottom / unknown
    pattern_text: str
    duration: str | None = None
    forming: bool = False
    priority: bool = False
    note: str = ""
    ok: bool = True
    error: str = ""


@dataclass
class BriefDay:
    day: str
    text: str
    items: list[BriefItem] = field(default_factory=list)
    updated_at: str = ""
    matches: list[dict[str, Any]] = field(default_factory=list)
    matched_alert_ids: list[str] = field(default_factory=list)


def _name_index() -> dict[str, str]:
    """中文名 / 别名 / 产品码 → 规范产品码。"""
    idx: dict[str, str] = {}
    for code, name in PRODUCT_NAMES.items():
        idx[name] = code
        idx[name.lower()] = code
        idx[code] = code
        idx[code.lower()] = code
        idx[code.upper()] = code
    for alias, code in _ALIASES.items():
        idx[alias] = code
        idx[alias.lower()] = code
    return idx


_NAME_INDEX = _name_index()


def _resolve_name(token: str) -> tuple[str, str] | None:
    text = token.strip().strip("，,、;； ")
    if not text:
        return None
    code = _NAME_INDEX.get(text) or _NAME_INDEX.get(text.lower()) or _NAME_INDEX.get(text.upper())
    if not code:
        return None
    name = (
        PRODUCT_NAMES.get(code)
        or PRODUCT_NAMES.get(code.lower())
        or PRODUCT_NAMES.get(code.upper())
        or text
    )
    return name, code


def _detect_direction(line: str) -> tuple[str, str]:
    if re.search(r"看跌|偏空|做空|空头", line):
        return "down", "看跌"
    if re.search(r"看涨|偏多|做多|多头", line):
        return "up", "看涨"
    return "unknown", ""


def _detect_pattern(line: str) -> tuple[str, str]:
    if "三重顶" in line:
        return "triple_top", "三重顶"
    if "三重底" in line:
        return "triple_bottom", "三重底"
    if "头肩顶" in line:
        return "head_top", "头肩顶"
    if "头肩底" in line:
        return "head_bottom", "头肩底"
    if "顶" in line and "底" not in line:
        return "head_top", "顶"
    if "底" in line and "顶" not in line:
        return "head_bottom", "底"
    return "unknown", ""


def _detect_duration(line: str) -> str | None:
    for pat, label in _DURATION_HINTS:
        if pat.search(line):
            return label
    return None


def parse_brief_text(text: str) -> list[BriefItem]:
    """把多行笔记拆成结构化条目；一行可含多个品种。"""
    items: list[BriefItem] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        direction, direction_text = _detect_direction(line)
        pattern, pattern_text = _detect_pattern(line)
        duration = _detect_duration(line)
        forming = "形成中" in line or "构筑中" in line
        priority = "重点" in line or "优先" in line

        # 方向词之前的品种段：PVC，PTA看跌 → PVC，PTA
        head = line
        for marker in ("看跌", "看涨", "偏空", "偏多", "做空", "做多"):
            if marker in head:
                head = head.split(marker, 1)[0]
                break
        # 去掉尾部残留标点
        head = head.strip(" ，,、;；")
        tokens = re.split(r"[，,、/;；\s]+", head) if head else []
        resolved: list[tuple[str, str]] = []
        for tok in tokens:
            hit = _resolve_name(tok)
            if hit:
                resolved.append(hit)
        # 整行也能直接是「菜粕看跌…」——上面 head 已是菜粕
        if not resolved and head:
            hit = _resolve_name(head)
            if hit:
                resolved.append(hit)

        if not resolved:
            items.append(
                BriefItem(
                    raw=line,
                    names=[],
                    product_codes=[],
                    direction=direction,
                    direction_text=direction_text,
                    pattern=pattern,
                    pattern_text=pattern_text,
                    duration=duration,
                    forming=forming,
                    priority=priority,
                    note=line,
                    ok=False,
                    error="未识别到品种",
                )
            )
            continue

        # 每个品种一条，方便对照列表
        for name, code in resolved:
            items.append(
                BriefItem(
                    raw=line,
                    names=[name],
                    product_codes=[code],
                    direction=direction,
                    direction_text=direction_text or ("看跌" if direction == "down" else "看涨" if direction == "up" else ""),
                    pattern=pattern,
                    pattern_text=pattern_text,
                    duration=duration,
                    forming=forming,
                    priority=priority,
                    note=line,
                    ok=direction != "unknown",
                    error="" if direction != "unknown" else "未识别涨跌方向",
                )
            )
    return items


def today_bj() -> date:
    return datetime.now(SHANGHAI).date()


def now_bj() -> datetime:
    return datetime.now(SHANGHAI)


def match_window_open(now: datetime | None = None) -> bool:
    wall = now or now_bj()
    if wall.tzinfo is None:
        wall = wall.replace(tzinfo=SHANGHAI)
    else:
        wall = wall.astimezone(SHANGHAI)
    return wall.timetz().replace(tzinfo=None) >= MATCH_AFTER


def _empty_store() -> dict[str, Any]:
    return {"days": {}}


def _load() -> dict[str, Any]:
    if not _STORE_PATH.is_file():
        return _empty_store()
    try:
        data = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty_store()
    data.setdefault("days", {})
    return data


def _save(data: dict[str, Any]) -> None:
    _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STORE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_STORE_PATH)


def get_brief(day: date | None = None) -> dict[str, Any]:
    d = (day or today_bj()).isoformat()
    with _LOCK:
        data = _load()
        row = data["days"].get(d) or {
            "day": d,
            "text": "",
            "items": [],
            "updated_at": "",
            "matches": [],
            "matched_alert_ids": [],
        }
    return row


def save_brief(text: str, day: date | None = None) -> dict[str, Any]:
    d = (day or today_bj()).isoformat()
    items = parse_brief_text(text)
    row = {
        "day": d,
        "text": text,
        "items": [asdict(it) for it in items],
        "updated_at": now_bj().replace(tzinfo=None).isoformat(timespec="seconds"),
        "matches": [],
        "matched_alert_ids": [],
    }
    with _LOCK:
        data = _load()
        old = data["days"].get(d) or {}
        # 保留已命中记录，换文案后按新 items 重算时仍可对照旧 id
        row["matched_alert_ids"] = list(old.get("matched_alert_ids") or [])
        row["matches"] = list(old.get("matches") or [])
        data["days"][d] = row
        # 只留近 60 天
        keys = sorted(data["days"].keys(), reverse=True)
        for key in keys[60:]:
            data["days"].pop(key, None)
        _save(data)
    return row


def _product_of_alert(alert: dict[str, Any]) -> str:
    extra = alert.get("extra") or {}
    symbol = str(extra.get("code") or alert.get("symbol") or "")
    # list API 可能已把 symbol 改成中文标题；优先 code / pattern
    if "·" in symbol or ("." not in symbol and not symbol.startswith("KQ.")):
        pattern = str(extra.get("pattern") or "")
        if "|" in pattern:
            symbol = pattern.split("|", 1)[0]
        else:
            disp = str(extra.get("display") or "")
            if "(" in disp and disp.endswith(")"):
                symbol = disp[disp.rfind("(") + 1 : -1]
    return _product_code_from_symbol(symbol)


def _codes_equal(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _alert_side(alert: dict[str, Any]) -> str:
    extra = alert.get("extra") or {}
    detail = extra.get("detail") or {}
    side = str(detail.get("side") or "")
    if side in ("long", "short"):
        return side
    kind = str(alert.get("kind") or "")
    if "底" in kind:
        return "long"
    if "顶" in kind:
        return "short"
    return ""


def _alert_pattern_key(alert: dict[str, Any]) -> str:
    kind = str(alert.get("kind") or "")
    if "三重顶" in kind:
        return "triple_top"
    if "三重底" in kind:
        return "triple_bottom"
    if "头肩顶" in kind or ("顶" in kind and "底" not in kind):
        return "head_top"
    if "头肩底" in kind or ("底" in kind and "顶" not in kind):
        return "head_bottom"
    return "unknown"


def _alert_on_day(alert: dict[str, Any], day: date) -> bool:
    for key in ("bar_time", "created_at"):
        raw = alert.get(key)
        if not raw:
            continue
        try:
            text = str(raw).replace("T", " ")[:19]
            dt = datetime.fromisoformat(text)
        except ValueError:
            continue
        # 库存可能是北京时间；按日期字符串比即可
        if dt.date() == day:
            return True
        # 夜盘 21:00 后常算下一交易日，但用户「当天汇总」按自然日/会话日都接受：
        # created_at 落在当天也算
    return False


def _item_matches_alert(item: dict[str, Any], alert: dict[str, Any]) -> bool:
    codes = [str(c) for c in (item.get("product_codes") or [])]
    prod = _product_of_alert(alert)
    if not codes or not any(_codes_equal(c, prod) for c in codes):
        return False

    direction = item.get("direction") or "unknown"
    side = _alert_side(alert)
    if direction == "down" and side and side != "short":
        return False
    if direction == "up" and side and side != "long":
        return False

    want = item.get("pattern") or "unknown"
    got = _alert_pattern_key(alert)
    if want != "unknown" and got != "unknown" and want != got:
        return False
    # 方向与形态互相印证：看跌却来了底，跳过
    if direction == "down" and got in ("head_bottom", "triple_bottom"):
        return False
    if direction == "up" and got in ("head_top", "triple_top"):
        return False

    dur = item.get("duration")
    if dur:
        extra = alert.get("extra") or {}
        if str(extra.get("duration") or "") != str(dur):
            return False
    return True


def _tag_alert(alert_id: str, brief_day: str, item: dict[str, Any]) -> None:
    """在 alerts.json 上打 daily_brief 标记，便于告警列表识别。"""
    from core.alert_store import _LOCK as alert_lock, _load as alert_load, _save as alert_save

    with alert_lock:
        data = alert_load()
        for row in data.get("alerts") or []:
            if row.get("id") != alert_id:
                continue
            extra = dict(row.get("extra") or {})
            extra["daily_brief"] = True
            extra["daily_brief_day"] = brief_day
            extra["daily_brief_priority"] = bool(item.get("priority"))
            extra["daily_brief_note"] = str(item.get("note") or "")[:120]
            row["extra"] = extra
            break
        alert_save(data)


def compute_matches(
    day: date | None = None,
    *,
    force: bool = False,
    tag: bool = True,
) -> dict[str, Any]:
    """对照当日汇总与当日告警。未到 14:45 且非 force 时只返回解析结果、不写命中。"""
    d = day or today_bj()
    brief = get_brief(d)
    items = brief.get("items") or []
    window = match_window_open() or force
    result: dict[str, Any] = {
        "day": d.isoformat(),
        "text": brief.get("text") or "",
        "items": items,
        "updated_at": brief.get("updated_at") or "",
        "window_open": match_window_open(),
        "match_after": MATCH_AFTER.strftime("%H:%M"),
        "matches": list(brief.get("matches") or []),
        "new_matches": [],
        "message": "",
    }
    if not items:
        result["message"] = "今天还没有写汇总"
        return result
    if not window:
        result["message"] = f"对照窗口 {MATCH_AFTER.strftime('%H:%M')} 后开启，当前仅展示解析预览"
        return result

    alerts = list_alerts(limit=200, include_superseded=False)
    day_alerts = [a for a in alerts if _alert_on_day(a, d)]
    # 抢跑半截 K 不作尾盘依据
    day_alerts = [
        a for a in day_alerts if not bool((a.get("extra") or {}).get("provisional"))
    ]

    known = set(brief.get("matched_alert_ids") or [])
    matches = list(brief.get("matches") or [])
    new_matches: list[dict[str, Any]] = []

    for item in items:
        if not item.get("ok") and not item.get("product_codes"):
            continue
        for alert in day_alerts:
            aid = str(alert.get("id") or "")
            if not aid or aid in known:
                continue
            if not _item_matches_alert(item, alert):
                continue
            extra = alert.get("extra") or {}
            symbol = str(extra.get("code") or alert.get("symbol") or "")
            name = str(extra.get("name") or get_display_name(symbol))
            hit = {
                "alert_id": aid,
                "symbol": symbol,
                "name": name,
                "kind": alert.get("kind"),
                "duration": extra.get("duration"),
                "bar_time": alert.get("bar_time"),
                "reason": alert.get("reason"),
                "priority": bool(item.get("priority")),
                "forming": bool(item.get("forming")),
                "brief_note": item.get("note"),
                "direction_text": item.get("direction_text"),
                "pattern_text": item.get("pattern_text"),
                "matched_at": now_bj().replace(tzinfo=None).isoformat(timespec="seconds"),
            }
            known.add(aid)
            matches.insert(0, hit)
            new_matches.append(hit)
            if tag:
                try:
                    _tag_alert(aid, d.isoformat(), item)
                except Exception:  # noqa: BLE001
                    pass

    # 重点优先，其余保持较新在前（上面 insert(0)）
    matches.sort(key=lambda m: (0 if m.get("priority") else 1))

    with _LOCK:
        data = _load()
        row = data["days"].get(d.isoformat()) or dict(brief)
        row["matches"] = matches[:100]
        row["matched_alert_ids"] = list(known)[-200:]
        data["days"][d.isoformat()] = row
        _save(data)

    result["matches"] = matches
    result["new_matches"] = new_matches
    result["message"] = (
        f"命中 {len(matches)} 条" + (f"（新增 {len(new_matches)}）" if new_matches else "")
        if matches
        else "对照窗口已开，暂无与汇总一致的告警"
    )
    return result


def refresh_matches_if_due() -> dict[str, Any] | None:
    """供 monitor 每轮调用：过了 14:45 才算。"""
    if not match_window_open():
        return None
    brief = get_brief()
    if not (brief.get("text") or "").strip():
        return None
    return compute_matches(tag=True)
