"""LLM 后端（可插拔）。

环境变量 PATTERN_ALIGN_LLM：
- manual（默认）：不开任何网络。把 prompt 写到 data/pattern_align/last_prompt.txt，
  你用豆包/任意模型跑，把 JSON 结果存成 last_verdict.json，再用 CLI 的 --from-file 读回。
- openai：走 OpenAI 兼容的 /chat/completions（豆包方舟、DeepSeek、OpenAI、本地 vLLM 都兼容）。
    需要 PA_BASE_URL（如 https://ark.cn-beijing.volces.com/api/v3）、PA_API_KEY、PA_MODEL。
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

_OUT = Path(__file__).resolve().parent.parent / "data" / "pattern_align"


def _out_dir() -> Path:
    _OUT.mkdir(parents=True, exist_ok=True)
    return _OUT


def last_prompt_path() -> Path:
    return _out_dir() / "last_prompt.txt"


def last_verdict_path() -> Path:
    return _out_dir() / "last_verdict.json"


def complete(prompt: str) -> str:
    backend = (os.environ.get("PATTERN_ALIGN_LLM") or "manual").strip().lower()
    if backend == "openai":
        return _openai_complete(prompt)
    # manual：落盘，交给用户外部跑
    last_prompt_path().write_text(prompt, encoding="utf-8")
    return ""


def _openai_complete(prompt: str) -> str:
    base = os.environ["PA_BASE_URL"].rstrip("/")
    key = os.environ["PA_API_KEY"]
    model = os.environ.get("PA_MODEL", "doubao-pro-32k")
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]