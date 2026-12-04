"""往 .env 里 upsert 变量（已存在就替换，不存在就追加），不重复、不动其它行。

用法（在生产机 /opt/futures_quant 下，.env 就在那儿）：
  docker run --rm -v $PWD:/app futures-quant-api python -u scripts/set_env.py \
      FEISHU_APP_ID='cli_真实id' FEISHU_APP_SECRET='真实secret'

可一次写多个 KEY=VALUE。以后再补群 ID 就再跑一次：
  ... scripts/set_env.py FEISHU_CHAT_ID='oc_真实chatid'
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env_path() -> Path:
    return Path(os.environ.get("PA_ENV_FILE") or (ROOT / ".env"))


def _mask(key: str, val: str) -> str:
    up = key.upper()
    secretish = any(t in up for t in ("SECRET", "KEY", "PASS", "TOKEN"))
    if not secretish:
        return val
    if len(val) <= 6:
        return "***"
    return f"{val[:4]}***{val[-2:]}"


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: python scripts/set_env.py KEY=VALUE [KEY=VALUE ...]")
        return
    pairs: list[tuple[str, str]] = []
    for arg in sys.argv[1:]:
        if "=" not in arg:
            print(f"跳过(不是 KEY=VALUE): {arg}")
            continue
        k, v = arg.split("=", 1)
        pairs.append((k.strip(), v))
    if not pairs:
        return

    path = _env_path()
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    index: dict[str, int] = {}
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s and not s.startswith("#") and "=" in s:
            index[s.split("=", 1)[0].strip()] = i

    for k, v in pairs:
        entry = f"{k}={v}"
        if k in index:
            lines[index[k]] = entry
        else:
            index[k] = len(lines)
            lines.append(entry)

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for k, v in pairs:
        print(f"已写入 {k}={_mask(k, v)}")
    print(f"文件: {path}")


if __name__ == "__main__":
    main()