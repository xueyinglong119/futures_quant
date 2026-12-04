"""列出飞书自建应用机器人所在的群（chat_id），给内嵌图片推送选目标群。

前置：.env 里配好 FEISHU_APP_ID / FEISHU_APP_SECRET，且机器人已被拉进目标群。
用法：
  docker run --rm --env-file .env -v $PWD:/app futures-quant-api \
      python -u scripts/feishu_list_chats.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
_CHATS_URL = "https://open.feishu.cn/open-apis/im/v1/chats"


def _post_json(url: str, body: dict) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    app_id = os.environ.get("FEISHU_APP_ID", "").strip()
    app_secret = os.environ.get("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        print("缺 FEISHU_APP_ID / FEISHU_APP_SECRET（放 .env 里）")
        return

    tok = _post_json(_TOKEN_URL, {"app_id": app_id, "app_secret": app_secret})
    if tok.get("code") != 0:
        print("取 tenant_access_token 失败:", tok.get("code"), tok.get("msg"))
        return
    token = tok["tenant_access_token"]
    print(f"tenant_access_token OK（{tok.get('expire', '?')}s）")

    items: list[dict] = []
    page_token = ""
    while True:
        url = f"{_CHATS_URL}?page_size=50"
        if page_token:
            url += f"&page_token={page_token}"
        try:
            data = _get_json(url, token)
        except urllib.error.HTTPError as exc:
            print("拉群列表 HTTP 错误:", exc.code, exc.read().decode("utf-8", "ignore")[:300])
            return
        if data.get("code") != 0:
            print("拉群列表失败:", data.get("code"), data.get("msg"),
                  "（检查是否开了 im:chat:readonly 权限、应用是否已发布）")
            return
        body = data.get("data") or {}
        items.extend(body.get("items") or [])
        page_token = body.get("page_token") or ""
        if not body.get("has_more"):
            break

    if not items:
        print("机器人当前不在任何群里。请在目标群「设置 → 群机器人 → 添加机器人」加上它再跑一次。")
        return
    print(f"\n共 {len(items)} 个群：")
    for it in items:
        print(f"  chat_id={it.get('chat_id')}  名称={it.get('name')!r}  模式={it.get('chat_mode')}")
    print("\n把要收告警那个群的 chat_id 填到 .env 的 FEISHU_CHAT_ID")


if __name__ == "__main__":
    main()