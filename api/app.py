"""HTTP API 服务"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.alert_store import add_alert, clear_alerts, list_alerts, mark_read, register_device
from core.hs_chart import render_hs_chart
from utils.symbols import get_display_name
from core.indicators import (
    bars_from_records,
    compute_overlay_indicators,
    latest_indicator_snapshot,
)
from core.kline_store import LABEL_TO_DURATION, connect, ensure_table, load_bars
from core.paper_trade import (
    account_snapshot,
    alert_execution,
    manual_close,
    manual_open,
    trading_board,
)
from core.market_data import DEFAULT_KLINE_SECONDS, get_today_klines
from core.push_notify import send_alert_push

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"

app = FastAPI(
    title="Futures Quant API",
    description="期货量化系统 HTTP 接口",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if WEB_DIR.is_dir():
    app.mount("/web", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


class CreateAlertBody(BaseModel):
    symbol: str
    kind: str
    reason: str
    bar_time: str
    extra: dict[str, Any] = Field(default_factory=dict)
    push: bool = True


class RegisterDeviceBody(BaseModel):
    token: str
    platform: str = "android"


class ManualOpenBody(BaseModel):
    alert_id: str
    side: Literal["long", "short"]
    price: float = Field(gt=0)
    lots: int = Field(1, ge=1, le=8)


@app.get("/")
def index() -> FileResponse:
    page = WEB_DIR / "fu_kline.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="页面不存在")
    return FileResponse(page)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/klines")
def api_klines(
    symbol: str = Query(..., description="合约号，如 MA609、CZCE.MA609"),
    date_str: str | None = Query(
        None,
        alias="date",
        description="日期 YYYY-MM-DD，默认今天",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    ),
    minutes: int = Query(
        DEFAULT_KLINE_SECONDS // 60,
        ge=1,
        le=1440,
        description="K 线周期（分钟），默认 30",
    ),
    time_label: Literal["start", "end"] = Query(
        "end",
        description="datetime 标注：end=国内软件常用时刻(默认)，start=第一根交易分钟",
    ),
    session_aligned: bool = Query(
        True,
        description="30分钟时按国内小节休市规则从1分钟K线合成",
    ),
) -> JSONResponse:
    """
    获取指定合约某自然日的 K 线数据。

    示例: GET /api/klines?symbol=MA609&date=2026-06-15&minutes=30
    """
    trade_date: date | None = None
    if date_str:
        try:
            trade_date = date.fromisoformat(date_str)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="date 格式应为 YYYY-MM-DD") from exc

    try:
        result = get_today_klines(
            symbol,
            trade_date=trade_date,
            duration_seconds=minutes * 60,
            time_label=time_label,
            session_aligned=session_aligned,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"获取 K 线失败: {exc}") from exc

    return JSONResponse(content=result)


@app.get("/api/indicators")
def api_indicators(
    symbol: str = Query(..., description="主连/合约，如 KQ.m@DCE.eg"),
    duration: str = Query(
        "1d",
        description="周期: 1m/3m/5m/10m/15m/30m/1h/2h/3h/4h/1d/1w/1mon",
    ),
    limit: int = Query(
        0,
        ge=0,
        le=5000,
        description="返回最近 N 根明细，0 表示只返回最新快照",
    ),
) -> JSONResponse:
    """
    基于已入库 K 线计算 MA / BOLL / EXPMA / 神奇九转。

    示例: GET /api/indicators?symbol=KQ.m@DCE.eg&duration=1d&limit=20
    """
    label = duration.strip().lower()
    if label not in LABEL_TO_DURATION:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的周期 {duration}，可选: {', '.join(LABEL_TO_DURATION)}",
        )

    conn = connect()
    ensure_table(conn)
    try:
        records = load_bars(conn, symbol.strip(), LABEL_TO_DURATION[label])
    finally:
        conn.close()

    if not records:
        raise HTTPException(status_code=404, detail="库中无该品种/周期数据")

    df = bars_from_records(records)
    enriched = compute_overlay_indicators(df)
    snap = latest_indicator_snapshot(enriched)

    payload: dict[str, Any] = {
        "symbol": symbol.strip(),
        "duration": label,
        "bars": len(enriched),
        "latest": snap,
    }
    if limit > 0:
        tail = enriched.tail(limit).copy()
        # datetime 转字符串，便于 JSON
        if "datetime_end" in tail.columns:
            tail["datetime_end"] = tail["datetime_end"].astype(str)
        for col in ("td_sell_nine", "td_buy_nine"):
            if col in tail.columns:
                tail[col] = tail[col].astype(bool)
        payload["series"] = json_safe_records(tail)
    return JSONResponse(content=payload)


def json_safe_records(df) -> list[dict[str, Any]]:
    import math

    import pandas as pd

    rows: list[dict[str, Any]] = []
    for rec in df.to_dict(orient="records"):
        clean: dict[str, Any] = {}
        for k, v in rec.items():
            if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
                clean[k] = None
            elif isinstance(v, (pd.Timestamp,)):
                clean[k] = str(v)
            else:
                clean[k] = v
        rows.append(clean)
    return rows


@app.get("/board")
def board_page() -> FileResponse:
    page = WEB_DIR / "paper.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="看板不存在")
    return FileResponse(page)


@app.get("/backtest")
def backtest_page() -> FileResponse:
    page = ROOT / "reports" / "backtest" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="回测尚未生成（reports/backtest/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/killed")
def backtest_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="被滤信号画廊尚未生成（reports/backtest/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/gap")
def backtest_gap_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_gap" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="跨断点回测尚未生成（reports/backtest_gap/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/gap/killed")
def backtest_gap_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_gap" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="跨断点被滤画廊尚未生成（reports/backtest_gap/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/pivot")
def backtest_pivot_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_pivot" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="枢轴对比回测尚未生成（reports/backtest_pivot/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/pivot/killed")
def backtest_pivot_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_pivot" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="枢轴对比被滤画廊尚未生成（reports/backtest_pivot/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/neck")
def backtest_neck_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_neck" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="颈线穿透闸回测尚未生成（reports/backtest_neck/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/neck/killed")
def backtest_neck_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_neck" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="颈线穿透闸被滤画廊尚未生成（reports/backtest_neck/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/strict")
def backtest_strict_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_strict" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="严格档画廊尚未生成（reports/backtest_strict/gallery_single.html 不存在，跑 scripts/replay_strict_tier.py）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/triple")
def backtest_triple_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_triple" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="三重顶底画廊尚未生成（reports/backtest_triple/gallery_single.html 不存在，跑 scripts/replay_triple.py）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/super")
def backtest_super_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_super" / "hits" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="超严格命中画廊尚未生成（跑 scripts/super_strict_ab.py --gallery）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/super/filtered")
def backtest_super_filtered_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_super" / "filtered" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="超严格被过滤画廊尚未生成（跑 scripts/super_strict_ab.py --gallery）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/prom")
def backtest_prom_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_prom" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="肩突出放宽回测尚未生成（reports/backtest_prom/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/prom/killed")
def backtest_prom_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_prom" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="肩突出放宽被滤画廊尚未生成（reports/backtest_prom/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/time")
def backtest_time_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_time" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="去时间闸回测尚未生成（reports/backtest_time/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/time/killed")
def backtest_time_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_time" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="去时间闸被滤画廊尚未生成（reports/backtest_time/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/sym")
def backtest_sym_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_sym" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="肩头对称闸回测尚未生成（reports/backtest_sym/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/sym/killed")
def backtest_sym_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_sym" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="肩头对称闸被滤画廊尚未生成（reports/backtest_sym/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/conf")
def backtest_conf_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_conf" / "gallery_single.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="确认极值肩回测尚未生成（reports/backtest_conf/gallery_single.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/backtest/conf/killed")
def backtest_conf_killed_page() -> FileResponse:
    page = ROOT / "reports" / "backtest_conf" / "gallery_killed.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="确认极值肩被滤画廊尚未生成（reports/backtest_conf/gallery_killed.html 不存在）")
    return FileResponse(page, media_type="text/html")


@app.get("/alerts")
def alerts_page() -> FileResponse:
    page = WEB_DIR / "alerts.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="告警页不存在")
    return FileResponse(page)


class _PaVerdict(BaseModel):
    label: Literal["PASS", "REJECT", "WEAK"]
    reason: str = ""
    golden: bool = False


def _pa_store():
    from pattern_align.store import CaseStore  # 局部导入，避免无库时影响启动

    return CaseStore()


@app.get("/pa")
def pa_review_page() -> FileResponse:
    page = WEB_DIR / "pa.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="审批页不存在")
    return FileResponse(page)


@app.get("/api/pa/pending")
def api_pa_pending(
    pattern: str | None = None,
    period: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
) -> dict[str, Any]:
    """待审判例（PENDING）：点位 + 图表链接，供审批页展示。"""
    store = _pa_store()
    try:
        rows = store.query(pattern=pattern, period=period)
        rows = [r for r in rows if r.get("label") in (None, "", "PENDING")]
        rows.sort(key=lambda r: (r.get("period") or "", r.get("pattern") or "", r["id"]))
        total = len(rows)
        for r in rows:
            r.pop("feat_json", None)
        return {"count": total, "cases": rows[:limit]}
    finally:
        store.close()


@app.post("/api/pa/case/{cid}/verdict")
def api_pa_verdict(cid: str, body: _PaVerdict) -> dict[str, Any]:
    """提交我的终审：写 label + 理由（+黄金集）。"""
    store = _pa_store()
    try:
        if store.get(cid) is None:
            raise HTTPException(status_code=404, detail="判例不存在")
        ok = store.update_label(cid, body.label, body.reason, golden=body.golden)
        return {"ok": bool(ok), "case_id": cid, "label": body.label}
    finally:
        store.close()


@app.get("/api/paper")
def api_paper(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    """模拟账户：本金、持仓、每笔开仓手续费和盈亏。"""
    conn = connect()
    try:
        return account_snapshot(conn, limit=limit)
    finally:
        conn.close()


@app.get("/api/paper/board")
def api_paper_board(
    day: str | None = Query(None, alias="date", description="北京时间日期 YYYY-MM-DD，默认今天"),
) -> dict[str, Any]:
    """按北京时间的某一天汇总模拟交易，并给出可切换的日期。"""
    selected: date | None = None
    if day:
        try:
            selected = date.fromisoformat(day.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD") from exc
    conn = connect()
    try:
        return trading_board(conn, selected)
    finally:
        conn.close()


@app.post("/api/paper/close")
def api_paper_close(trade_id: int = Query(..., ge=1, description="持仓单号")) -> dict[str, Any]:
    """手动平掉一笔模拟持仓，按最新入库价成交。"""
    conn = connect()
    try:
        try:
            result = manual_close(conn, trade_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **result}
    finally:
        conn.close()


@app.post("/api/paper/open")
def api_paper_open(body: ManualOpenBody) -> dict[str, Any]:
    """告警页手动开仓：价位由用户填，止盈止损仍按这条告警的形态高度，默认 1 手。"""
    alert = next(
        (
            a
            for a in list_alerts(limit=1000, include_superseded=True)
            if a.get("id") == body.alert_id.strip()
        ),
        None,
    )
    if alert is None:
        raise HTTPException(status_code=404, detail="告警不存在")
    extra = alert.get("extra") or {}
    if extra.get("provisional"):
        raise HTTPException(status_code=400, detail="抢跑提醒那根 K 线还没收线，不支持手动开仓")
    detail = extra.get("detail") or {}
    duration_sec = extra.get("duration_sec")
    if not duration_sec:
        duration_sec = LABEL_TO_DURATION.get(str(extra.get("duration") or ""))
    if not duration_sec:
        raise HTTPException(status_code=400, detail="这条告警没有周期信息")
    conn = connect()
    try:
        try:
            result = manual_open(
                conn,
                symbol=str(alert["symbol"]),
                duration_sec=int(duration_sec),
                side=body.side,
                price=float(body.price),
                swing=detail.get("swing"),
                extreme=detail.get("extreme"),
                head=detail.get("head"),
                alert_id=str(alert["id"]),
                lots=body.lots,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **result}
    finally:
        conn.close()


@app.get("/api/alerts")
def api_list_alerts(
    limit: int = Query(50, ge=1, le=200),
    unread_only: bool = Query(False),
    duration: str | None = Query(None),
    provisional: bool | None = Query(None),
    strict: bool | None = Query(None),
    super_strict: bool | None = Query(None),
    conflict: bool | None = Query(None),
) -> dict[str, Any]:
    items = list_alerts(
        limit=limit,
        unread_only=unread_only,
        duration=duration,
        provisional=provisional,
        strict=strict,
        super_strict=super_strict,
        conflict=conflict,
    )
    for item in items:
        symbol = str(item.get("symbol") or "")
        extra = item.get("extra") or {}
        if not isinstance(extra, dict):
            extra = {}
        name = str(extra.get("name") or (get_display_name(symbol) if symbol else ""))
        duration = str(extra.get("duration") or "")
        extra = {
            **extra,
            "name": name,
            "code": symbol,
            "display": f"{name}({symbol})" if name else symbol,
        }
        item["extra"] = extra
        # 旧版 App 只展示 symbol · kind，这里直接返回可读标题
        title = name or symbol
        if duration:
            title = f"{title} · {duration}"
        item["symbol"] = title
    return {"count": len(items), "alerts": items}


@app.get("/api/alerts/{alert_id}/execution")
def api_alert_execution(alert_id: str) -> dict[str, Any]:
    """告警对应的模拟执行情况：开仓价/手数/止盈止损/浮动或净盈亏。"""
    conn = connect()
    try:
        result = alert_execution(conn, alert_id.strip())
    finally:
        conn.close()
    if not result.get("opened"):
        alert = next(
            (
                a
                for a in list_alerts(limit=1000, include_superseded=True)
                if a.get("id") == alert_id.strip()
            ),
            None,
        )
        if alert and (alert.get("extra") or {}).get("provisional"):
            # 抢跑本来就不开仓，别套「资金不够/已有持仓」这句默认解释
            result["note"] = "抢跑提醒只预警，按设计不开仓；收线后另有正式告警"
    return result


@app.get("/api/alerts/{alert_id}/chart.png")
def api_alert_chart(alert_id: str) -> Response:
    """告警的形态 K 线图：蜡烛 + 三个极值点标记 + 颈线（头肩=左/头/右，三重=顶1/顶2/顶3）。"""
    alert = next(
        (
            a
            for a in list_alerts(limit=1000, include_superseded=True)
            if a.get("id") == alert_id.strip()
        ),
        None,
    )
    if alert is None:
        raise HTTPException(404, "告警不存在")
    extra = alert.get("extra") or {}
    detail = extra.get("detail") or {}
    duration_sec = extra.get("duration_sec")
    if not detail or not duration_sec:
        raise HTTPException(404, "该告警没有形态关键点")
    conn = connect()
    try:
        png = render_hs_chart(alert["symbol"], int(duration_sec), alert["bar_time"], detail, conn)
    finally:
        conn.close()
    if not png:
        raise HTTPException(404, "没有可画的 K 线")
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.get("/api/alerts/{alert_id}/large-chart.png")
def api_alert_large_chart(alert_id: str) -> Response:
    """周期冲突告警的大周期形态图：取 extra.large_chart_detail 画反向大形态。"""
    alert = next(
        (
            a
            for a in list_alerts(limit=1000, include_superseded=True)
            if a.get("id") == alert_id.strip()
        ),
        None,
    )
    if alert is None:
        raise HTTPException(404, "告警不存在")
    extra = alert.get("extra") or {}
    large_detail = dict(extra.get("large_chart_detail") or {})
    # 注意：extra.conflict 存的是 bool 标记；判决详情在 extra.tf_conflict
    verdict = extra.get("tf_conflict")
    if not isinstance(verdict, dict):
        raw = extra.get("conflict")
        verdict = raw if isinstance(raw, dict) else {}
    larges = verdict.get("large") or []
    if larges:
        from core.tf_conflict import large_pattern_chart_detail

        try:
            large_detail = large_pattern_chart_detail(larges[0])
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"大周期形态点位解析失败: {exc}") from exc
    if not large_detail:
        raise HTTPException(404, "该告警没有大周期形态关键点")
    # 仅有 large_chart_detail 的旧卡：用 pattern_kind 纠正 side
    pk = str(large_detail.get("pattern_kind") or "")
    if "底" in pk:
        large_detail["side"] = "long"
    elif "顶" in pk:
        large_detail["side"] = "short"
    duration_sec = large_detail.get("duration_sec") or extra.get("duration_sec")
    if not duration_sec:
        raise HTTPException(404, "缺大周期周期信息")
    # 用 as_of/告警时刻作右边界，才能覆盖突破后的确认段
    bar_time = (
        (larges[0].get("as_of") if larges else None)
        or large_detail.get("right_time")
        or alert.get("bar_time")
    )
    # list API 会把 symbol 改成中文标题；画图必须用合约代码
    symbol = str(alert.get("symbol") or "")
    if "·" in symbol or not ("." in symbol or symbol.startswith("KQ.")):
        # 从 pattern 键 / display 里抠：SHFE.br2701|60|...
        pattern = str(extra.get("pattern") or "")
        if "|" in pattern:
            symbol = pattern.split("|", 1)[0]
        else:
            disp = str(extra.get("display") or "")
            if "(" in disp and disp.endswith(")"):
                symbol = disp[disp.rfind("(") + 1 : -1]
    if not symbol:
        raise HTTPException(404, "缺合约代码")
    conn = connect()
    try:
        try:
            png = render_hs_chart(
                symbol, int(duration_sec), str(bar_time), large_detail, conn
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"大周期画图失败: {exc}") from exc
    finally:
        conn.close()
    if not png:
        raise HTTPException(404, f"没有可画的 K 线 ({symbol} {duration_sec}s)")
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.post("/api/alerts/clear")
def api_clear_alerts() -> dict[str, Any]:
    """清空历史告警（启动误刷 / 测试数据）。"""
    n = clear_alerts()
    return {"cleared": n}


@app.post("/api/alerts")
def api_create_alert(body: CreateAlertBody) -> dict[str, Any]:
    alert = add_alert(
        symbol=body.symbol.strip(),
        kind=body.kind.strip(),
        reason=body.reason.strip(),
        bar_time=body.bar_time.strip(),
        extra=body.extra,
    )
    push_result: dict[str, Any] = {"sent": 0}
    if body.push:
        push_result = send_alert_push(alert)
    return {"alert": alert.__dict__, "push": push_result}


@app.post("/api/alerts/read")
def api_mark_alerts_read(
    alert_id: str | None = Query(None),
    all_alerts: bool = Query(False, alias="all"),
) -> dict[str, Any]:
    if not all_alerts and not alert_id:
        raise HTTPException(status_code=400, detail="请提供 alert_id 或 all=true")
    n = mark_read(alert_id=alert_id, all_alerts=all_alerts)
    return {"updated": n}


@app.post("/api/devices/register")
def api_register_device(body: RegisterDeviceBody) -> dict[str, Any]:
    try:
        device = register_device(body.token, body.platform)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"device": device.__dict__}


class DailyBriefBody(BaseModel):
    text: str = ""
    date: str | None = None


@app.get("/api/daily-brief")
def api_get_daily_brief(date_str: str | None = Query(None, alias="date")) -> dict[str, Any]:
    """当日盘面汇总：原文 + 解析条目；过 14:45 会顺带刷新命中。"""
    from datetime import date as date_cls

    from core.daily_brief import compute_matches

    day = date_cls.fromisoformat(date_str) if date_str else None
    return compute_matches(day, tag=True)


@app.put("/api/daily-brief")
def api_put_daily_brief(body: DailyBriefBody) -> dict[str, Any]:
    """保存每日汇总文本并立即解析。"""
    from datetime import date as date_cls

    from core.daily_brief import compute_matches, save_brief

    day = date_cls.fromisoformat(body.date) if body.date else None
    row = save_brief(body.text or "", day=day)
    matched = compute_matches(day, tag=True)
    return {
        **row,
        "window_open": matched.get("window_open"),
        "match_after": matched.get("match_after"),
        "matches": matched.get("matches") or row.get("matches") or [],
        "message": matched.get("message") or "",
    }


@app.get("/api/daily-brief/matches")
def api_daily_brief_matches(
    date_str: str | None = Query(None, alias="date"),
    force: bool = Query(False),
) -> dict[str, Any]:
    """尾盘对照结果列表：汇总判断与系统告警一致的条目。"""
    from datetime import date as date_cls

    from core.daily_brief import compute_matches

    day = date_cls.fromisoformat(date_str) if date_str else None
    return compute_matches(day, force=force, tag=True)
