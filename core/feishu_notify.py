"""严格档、三重与抢跑告警推送到飞书群机器人（自定义机器人 webhook）。

小米等国产 ROM 的厂商推送通道只对企业开发者开放，个人主体接不了，App 被杀后
自己的长连接也就收不到——所以「不打开 App 也要亮屏」这件事改由飞书 App 自己的
保活来扛：机器人消息到达即系统通知，亮屏、横幅、响铃都归手机系统管。

推三种：严格档（全市场实测约 0.8 条/交易日）、三重、抢跑（半截 K 上的提醒，
11-21 用户裁决加入）。常规档收线后的那条仍只进 App 列表。
抢跑每根 K 只发一次，但收线后同一形态会再推一次正式卡（两个引擎各记各的账）。
官方限流 100 次/分钟、5 次/秒，但**同一秒连发多张卡片会撞平台级限流**
（`code 11232 frequency limited`，11-20 22:00 一口气出 OI/RM/m 三条严格档时实测丢 3 张），
所以发送串行化并留最小间隔，撞 11232 时退避重试。

配置全走环境变量，缺 URL 就整条静默跳过，不影响告警本身落库：
`FEISHU_WEBHOOK_URL` 机器人地址、`FEISHU_WEBHOOK_SECRET` 机器人开了「签名校验」才填、
`HS_PUBLIC_BASE` 配了就在卡片上加一个「形态图」按钮、`HS_FEISHU_NOTIFY=0` 关掉。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from core.alert_store import Alert

# 配置在发送时现读，不在 import 时读：本模块可能比 config.settings 的 load_dotenv
# 更早被 import，模块级求值会把 .env 里的机器人地址读成空、整条通道静默失效。
_CARD_TEMPLATE = "red"

# 推送在线程里跑，同批告警会同时进来；串行化 + 最小间隔，撞限流再退避重试。
_SEND_LOCK = threading.Lock()
_LAST_SEND_AT = 0.0
_MIN_GAP_SEC = 0.6
_RATE_LIMIT_CODE = 11232
_MAX_ATTEMPTS = 3


def _cfg() -> tuple[str, str, str, bool]:
    return (
        os.environ.get("FEISHU_WEBHOOK_URL", "").strip(),
        os.environ.get("FEISHU_WEBHOOK_SECRET", "").strip(),
        os.environ.get("HS_PUBLIC_BASE", "").strip().rstrip("/"),
        os.environ.get("HS_FEISHU_NOTIFY", "1") != "0",
    )


def sign(timestamp: int, secret: str) -> str:
    """飞书官方口径：以 `"{timestamp}\\n{secret}"` 为 **key**、空字节串为消息做 HmacSHA256，再 base64。

    注意 key 和 message 的位置和常规用法相反，写反了服务端会报字段校验失败。
    """
    key = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(key, msg=b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def build_card(alert: Alert, public_base: str = "") -> dict[str, Any]:
    """把一条严格档告警排成飞书交互卡片。"""
    extra = alert.extra or {}
    base = (public_base or "").strip().rstrip("/")
    name = extra.get("name") or alert.symbol
    duration = extra.get("duration") or ""
    # kind 在严格档已带「·严格」后缀，标题不再重复写一遍
    title = f"{name} {duration} {alert.kind}".strip()

    lines = [f"**{alert.reason}**", f"K线 {alert.bar_time}"]
    detail = extra.get("detail") or {}
    # measured 只有三重通道会带，头肩的形态高度在 swing 里
    measured = detail.get("measured")
    swing = detail.get("swing")
    facts = []
    if isinstance(measured, (int, float)):
        facts.append(f"量度目标 {measured:.0f}")
    if isinstance(swing, (int, float)):
        facts.append(f"形态高度 {swing:.0f}")
    if facts:
        lines.append(" · ".join(facts))

    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}}
    ]
    if base and alert.id:
        actions: list[dict[str, Any]] = [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "看形态图"},
                "url": f"{base}/api/alerts/{alert.id}/chart.png",
            }
        ]
        if extra.get("conflict") and extra.get("large_chart_detail"):
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "看大周期形态图"},
                    "url": f"{base}/api/alerts/{alert.id}/large-chart.png",
                }
            )
        elements.append({"tag": "action", "actions": actions})
    tail = [t for t in (alert.symbol, duration, str(detail.get("pattern_kind") or "")) if t]
    elements.append(
        {
            "tag": "note",
            "elements": [{"tag": "plain_text", "content": " · ".join(tail)}],
        }
    )
    return {
        "config": {"wide_title_mode": True, "enable_forward": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": _CARD_TEMPLATE,
        },
        "elements": elements,
    }


def send_alert_feishu(alert: Alert) -> dict[str, Any]:
    """发送严格档告警；返回口径与 `send_alert_push` 一致，方便同一行日志打出来。"""
    global _LAST_SEND_AT
    url, secret, public_base, enabled = _cfg()
    if not enabled:
        return {"sent": 0, "detail": "disabled"}
    if not url:
        return {"sent": 0, "detail": "no_webhook"}

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": build_card(alert, public_base),
    }
    if secret:
        ts = int(time.time())
        payload["timestamp"] = str(ts)
        payload["sign"] = sign(ts, secret)

    body: dict[str, Any] | None = None
    error = ""
    with _SEND_LOCK:
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            gap = _MIN_GAP_SEC - (time.monotonic() - _LAST_SEND_AT)
            if gap > 0:
                time.sleep(gap)
            _LAST_SEND_AT = time.monotonic()
            body, error = _post(url, payload)
            if body is None:
                break
            if body.get("code") != _RATE_LIMIT_CODE:
                break
            if attempt < _MAX_ATTEMPTS:
                time.sleep(1.0 * attempt)

    if body is None:
        return {"sent": 0, "error": error}

    code = body.get("code")
    if code == 0:
        return {"sent": 1}
    # 非 0 都当失败：11232 限流（已重试仍失败）、9499 请求体格式错、签名错也是这一路
    return {"sent": 0, "code": code, "msg": body.get("msg")}


def send_ops_text(title: str, body: str) -> dict[str, Any]:
    """运维类纯文本推送（入库僵死、水位超时等），与形态告警共用 webhook。"""
    global _LAST_SEND_AT
    url, secret, _public_base, enabled = _cfg()
    if not enabled:
        return {"sent": 0, "detail": "disabled"}
    if not url:
        return {"sent": 0, "detail": "no_webhook"}

    text = f"{title.strip()}\n{body.strip()}".strip()
    payload: dict[str, Any] = {
        "msg_type": "text",
        "content": {"text": text},
    }
    if secret:
        ts = int(time.time())
        payload["timestamp"] = str(ts)
        payload["sign"] = sign(ts, secret)

    body_resp: dict[str, Any] | None = None
    error = ""
    with _SEND_LOCK:
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            gap = _MIN_GAP_SEC - (time.monotonic() - _LAST_SEND_AT)
            if gap > 0:
                time.sleep(gap)
            _LAST_SEND_AT = time.monotonic()
            body_resp, error = _post(url, payload)
            if body_resp is None:
                break
            if body_resp.get("code") != _RATE_LIMIT_CODE:
                break
            if attempt < _MAX_ATTEMPTS:
                time.sleep(1.0 * attempt)

    if body_resp is None:
        return {"sent": 0, "error": error}
    if body_resp.get("code") == 0:
        return {"sent": 1}
    return {"sent": 0, "code": body_resp.get("code"), "msg": body_resp.get("msg")}


def _post(url: str, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8")), ""
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return None, str(exc)
