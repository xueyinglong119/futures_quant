"""判例检索：先按 pattern+周期硬过滤（30m 和 1h 不混，避免互相污染），再算余弦相似度取 top-k。"""

from __future__ import annotations

import json
from typing import Any

import numpy as np

from pattern_align.features import shape_features


def retrieve(store, case: dict[str, Any], k: int = 5) -> list[tuple[float, dict]]:
    qv = np.asarray(case.get("feat") or shape_features(case), dtype=float)
    qn = np.linalg.norm(qv) + 1e-9
    cands = store.query(pattern=case.get("pattern"), period=case.get("period"))
    scored: list[tuple[float, dict]] = []
    for c in cands:
        # 未审（PENDING）判例不参与召回：它还没我的结论和理由，召回进来只会污染
        if c.get("label") in (None, "", "PENDING"):
            continue
        try:
            v = np.asarray(json.loads(c.get("feat_json") or "[]"), dtype=float)
        except Exception:  # noqa: BLE001
            continue
        if v.shape != qv.shape:
            continue
        cos = float(qv @ v / (qn * (np.linalg.norm(v) + 1e-9)))
        scored.append((cos, c))
    scored.sort(key=lambda x: -x[0])
    return scored[:k]