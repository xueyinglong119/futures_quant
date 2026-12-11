"""交易时段入库健康：看 1m 水位是否还在往前走。

ingest 卡在天勤订阅/C 扩展里时，进程可能还活着、SIGALRM 也抛不出来，
但库里的 1m datetime_end 会停住。monitor 侧用这条水位做旁路观测，
超时就飞书运维告警——比依赖挂死进程自己喊救命更靠谱。
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from typing import Any

from pymysql.connections import Connection

from core.feishu_notify import send_ops_text
from core.kline_store import DURATION_1M, TABLE_NAME
from core.realtime_pipeline import TZ, in_trading_window

# 交易时段内，全市场 1m 最新水位落后于「现在」超过这么久 → 认定入库僵死
STALE_SEC = float(os.environ.get("INGEST_STALE_SEC", "600"))  # 10 分钟
# 进入交易窗口后给订阅冷启动留一点时间，避免开盘刚连上就误报
BOOTSTRAP_GRACE_SEC = float(os.environ.get("INGEST_BOOTSTRAP_GRACE_SEC", "480"))  # 8 分钟
# 同一次僵死期间的重复推送间隔
ALERT_COOLDOWN_SEC = float(os.environ.get("INGEST_STALE_ALERT_COOLDOWN_SEC", "1800"))
# monitor 轮询里多久查一次水位（不必每 0.5s）
CHECK_EVERY_SEC = float(os.environ.get("INGEST_HEALTH_CHECK_SEC", "60"))


def max_1m_datetime_end(conn: Connection) -> datetime | None:
    """全市场 1m 最新 datetime_end（一条 SQL，不按品种扫）。"""
    sql = f"""
    SELECT MAX(datetime_end) FROM `{TABLE_NAME}`
    WHERE duration_sec=%s
    """
    with conn.cursor() as cur:
        cur.execute(sql, (DURATION_1M,))
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def session_start(now: datetime | None = None) -> datetime | None:
    """当前交易窗口起点。休市返回 None。"""
    now = now or datetime.now(TZ)
    if not in_trading_window(now):
        return None
    return _aware(now) - timedelta(seconds=window_elapsed_sec(now))


def session_closed_tail(watermark: datetime | None, now: datetime | None = None) -> bool:
    """收盘留白里，水位已经停在最后一根，不当僵死。

    夜盘最长收到 02:30，1m 水位常见 02:29；交易窗留到 02:40 等那根写完。
    02:29 再过 10 分钟仍在窗口内，会误报「614s 没更新」。
    水位明显早于 02:29（例如停在 01:00）仍算僵死。
    """
    if watermark is None:
        return False
    now = _aware(now or datetime.now(TZ))
    hm = now.hour * 60 + now.minute
    if not (2 * 60 + 30 <= hm <= 2 * 60 + 40):
        return False
    wm = _aware(watermark)
    last = now.replace(hour=2, minute=29, second=0, microsecond=0)
    return wm >= last


def lag_seconds(watermark: datetime | None, now: datetime | None = None) -> float | None:
    """本交易窗口内的落后秒数；库空则 None。

    夜盘 02:30 收完到日盘 09:00 再开，水位停在 02:29 是休市，不是僵死。
    只从本窗口起点算：水位还在上一时段 → 落后 = 本窗口已开多久；
    已有本窗口新 K → 落后 = 现在 − 最新水位。
    """
    if watermark is None:
        return None
    now = now or datetime.now(TZ)
    now_a = _aware(now)
    wm = _aware(watermark)
    start = session_start(now_a)
    if start is not None and wm < start:
        return max(0.0, (now_a - start).total_seconds())
    return max(0.0, (now_a - wm).total_seconds())


def window_elapsed_sec(now: datetime | None = None) -> float:
    """当前连续交易窗口已开多久（从最近一次窗口起点算）。

    日盘上午 08:58、下午 13:28、夜盘 20:58；凌晨夜盘续市按 20:58 起算会偏大，
    只用于「开盘后 grace」，偏大只会更晚告警，不会误报。
    """
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    else:
        now = now.astimezone(TZ)
    hm = now.hour * 60 + now.minute
    if hm >= 20 * 60 + 58 or hm <= 2 * 60 + 40:
        start_hm = 20 * 60 + 58
        if hm <= 2 * 60 + 40:
            # 跨日：从昨晚 20:58 起
            elapsed_min = (hm + 24 * 60) - start_hm
        else:
            elapsed_min = hm - start_hm
    elif 8 * 60 + 58 <= hm <= 11 * 60 + 35:
        elapsed_min = hm - (8 * 60 + 58)
    elif 13 * 60 + 28 <= hm <= 15 * 60 + 5:
        elapsed_min = hm - (13 * 60 + 28)
    else:
        return 0.0
    return float(elapsed_min * 60 + now.second)


class IngestHealthWatcher:
    """挂在 monitor 主循环上：交易时段定期查 1m 水位，超时飞书告警。"""

    def __init__(
        self,
        *,
        stale_sec: float = STALE_SEC,
        bootstrap_grace_sec: float = BOOTSTRAP_GRACE_SEC,
        cooldown_sec: float = ALERT_COOLDOWN_SEC,
        check_every_sec: float = CHECK_EVERY_SEC,
    ) -> None:
        self.stale_sec = float(stale_sec)
        self.bootstrap_grace_sec = float(bootstrap_grace_sec)
        self.cooldown_sec = float(cooldown_sec)
        self.check_every_sec = float(check_every_sec)
        self._last_check_mono = 0.0
        self._last_alert_mono = 0.0
        self._was_stale = False

    def maybe_check(self, conn: Connection, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(TZ)
        mono = time.monotonic()
        if mono - self._last_check_mono < self.check_every_sec:
            return {"skipped": True, "reason": "throttle"}
        self._last_check_mono = mono

        if not in_trading_window(now):
            self._was_stale = False
            return {"skipped": True, "reason": "off_hours"}

        if window_elapsed_sec(now) < self.bootstrap_grace_sec:
            return {"skipped": True, "reason": "bootstrap_grace"}

        wm = max_1m_datetime_end(conn)
        if session_closed_tail(wm, now):
            self._was_stale = False
            return {"skipped": True, "reason": "session_closed", "watermark": wm}
        lag = lag_seconds(wm, now)
        if lag is None:
            # 库完全空：开盘 grace 过后仍无 1m，同样告警
            lag = self.stale_sec + 1.0

        if lag < self.stale_sec:
            if self._was_stale:
                self._was_stale = False
                send_ops_text(
                    "【入库恢复】1m K 线水位已恢复更新",
                    f"最新水位 {wm}\n落后约 {lag:.0f}s\n时间 {now:%Y-%m-%d %H:%M:%S}",
                )
                print(
                    f"[health] 1m 水位已恢复 wm={wm} lag={lag:.0f}s",
                    flush=True,
                )
            return {"ok": True, "watermark": wm, "lag_sec": lag}

        # 僵死
        self._was_stale = True
        print(
            f"[health] 1m 水位停滞 lag={lag:.0f}s>= {self.stale_sec:.0f}s wm={wm}",
            flush=True,
        )
        if mono - self._last_alert_mono < self.cooldown_sec:
            return {
                "ok": False,
                "watermark": wm,
                "lag_sec": lag,
                "alerted": False,
                "reason": "cooldown",
            }

        self._last_alert_mono = mono
        detail = send_ops_text(
            "【入库异常】交易时段 1m K 线长时间未更新",
            (
                f"判定：服务/ingest 可能僵死或断行情\n"
                f"本时段已约 {lag:.0f}s 没有新的 1m（阈值 {self.stale_sec:.0f}s，休市空档不算）\n"
                f"最新水位 {wm}\n"
                f"时间 {now:%Y-%m-%d %H:%M:%S}\n"
                f"建议：查 reports/ingest.log，必要时 "
                f"docker compose restart futures-ingest 后跑 repair"
            ),
        )
        print(f"[health] 已推飞书运维告警 {detail}", flush=True)
        return {
            "ok": False,
            "watermark": wm,
            "lag_sec": lag,
            "alerted": True,
            "feishu": detail,
        }
