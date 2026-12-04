"""思维范式同步（形态判例对齐）最小项目。

模块：
- rules.md      你的判定手册（唯一事实源，带版本）
- store.py      判例库（SQLite：点位 + 我的理由 + 规则版本 + 黄金集）
- features.py   形态 → 7 维几何特征
- retriever.py  按 pattern+周期硬过滤 + 余弦召回
- agent.py      review / feedback / 提议改规则 / 黄金集回归
- llm.py        LLM 后端（manual 默认 / openai 兼容）
- cli.py        命令行：python -m pattern_align ...
"""

from pattern_align.store import CaseStore  # noqa: F401