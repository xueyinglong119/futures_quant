"""判例库：SQLite 存「我终审的形态 + 我的理由」，可检索、可回溯规则版本。

设计要点（对应用户方案四）：
- cases 表存的不只是 label，还有 `my_reason`（你的原话/思考逻辑）——模型学的是你的推理，不是死记标签。
- 每次判例都记 `rule_version`，方便追溯"这条是按哪版手册判的"。
- 规则手册 rules.md 是唯一事实源；本模块只负责读/写与升版本，不自动改。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

_DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "pattern_cases.db"
_RULES_PATH = Path(__file__).resolve().parent / "rules.md"
_VERSION_RE = re.compile(r"版本[:：]\s*(v\d+)", re.IGNORECASE)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  id            TEXT PRIMARY KEY,
  created_at    TEXT,
  symbol        TEXT,
  period        TEXT,
  pattern       TEXT,
  p_ls REAL, p_head REAL, p_rs REAL, p_neck1 REAL, p_neck2 REAL,
  bar_span      INTEGER,
  feat_json     TEXT,
  label         TEXT,
  my_reason     TEXT,
  model_first   TEXT,
  rule_version  TEXT,
  img_path      TEXT,
  golden        INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_cases_pat ON cases(pattern, period);
"""


def db_path() -> Path:
    p = Path(os.environ.get("PA_DB") or _DEFAULT_DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def rules_path() -> Path:
    return Path(os.environ.get("PA_RULES") or _RULES_PATH)


class CaseStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------------- 规则手册 ----------------
    def read_rules(self) -> str:
        rp = rules_path()
        return rp.read_text(encoding="utf-8") if rp.exists() else ""

    def rule_version(self) -> str:
        m = _VERSION_RE.search(self.read_rules())
        return m.group(1) if m else "v0"

    def write_rules(self, new_md: str, bump: bool = True) -> str:
        """只在你确认后调用。bump=True 自动把版本号 +1。"""
        rp = rules_path()
        text = new_md
        if bump:
            cur = self.rule_version()
            m = re.match(r"v(\d+)", cur)
            nxt = f"v{(int(m.group(1)) + 1) if m else 1}"
            if _VERSION_RE.search(text):
                text = _VERSION_RE.sub(f"版本: {nxt}", text, count=1)
            else:
                text = f"> 版本: {nxt}\n\n{text}"
        rp.write_text(text, encoding="utf-8")
        return self.rule_version()

    # ---------------- 判例 ----------------
    def insert_case(self, case: dict[str, Any], *, label: str, my_reason: str,
                    model_first: str = "", golden: bool = False) -> str:
        cid = case.get("id") or f"c_{uuid.uuid4().hex[:12]}"
        self.conn.execute(
            """INSERT OR REPLACE INTO cases
               (id, created_at, symbol, period, pattern, p_ls, p_head, p_rs,
                p_neck1, p_neck2, bar_span, feat_json, label, my_reason,
                model_first, rule_version, img_path, golden)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cid,
                case.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
                case.get("symbol"), case.get("period"), case.get("pattern"),
                case.get("p_ls"), case.get("p_head"), case.get("p_rs"),
                case.get("p_neck1"), case.get("p_neck2"), case.get("bar_span"),
                json.dumps(case.get("feat", []), ensure_ascii=False),
                label, my_reason, model_first, self.rule_version(),
                case.get("img_path", ""), 1 if golden else 0,
            ),
        )
        self.conn.commit()
        return cid

    def query(self, pattern: str | None = None, period: str | None = None) -> list[dict]:
        sql = "SELECT * FROM cases WHERE 1=1"
        args: list[Any] = []
        if pattern:
            sql += " AND pattern=?"
            args.append(pattern)
        if period:
            sql += " AND period=?"
            args.append(period)
        rows = self.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def get(self, cid: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        return dict(r) if r else None

    def update_label(self, cid: str, label: str, my_reason: str,
                     model_first: str = "", golden: bool | None = None) -> bool:
        """在已有判例上改结论/理由（保持点位与特征不变）。用于对 PENDING 卡片批注。"""
        sql = "UPDATE cases SET label=?, my_reason=?, model_first=?"
        args: list[Any] = [label, my_reason, model_first]
        if golden is not None:
            sql += ", golden=?"
            args.append(1 if golden else 0)
        sql += " WHERE id=?"
        args.append(cid)
        cur = self.conn.execute(sql, args)
        self.conn.commit()
        return cur.rowcount > 0

    def golden_ids(self) -> list[str]:
        rows = self.conn.execute("SELECT id FROM cases WHERE golden=1").fetchall()
        return [r["id"] for r in rows]

    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0])