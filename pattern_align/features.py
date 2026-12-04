"""形态特征：把一条头肩/三重压成可比的 7 维几何向量（相对头部深度归一化），用于召回判例。

同时提供 `case_from_detail()`：把我们检测结果里的 `detail` 适配成判例外壳。
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np

PATTERN_TF_SUFFIX = {"top": "hs_top", "bottom": "hs_bottom"}


def _case_id(symbol: str, period: str, pattern: str, detail: dict[str, Any]) -> str:
    """确定性 id：同一形态（import 与后续 feedback）落到同一个 case，不会重复。"""
    pid = str(detail.get("pattern_id") or "")
    if pid:
        raw = f"{symbol}|{period}|{pid}"
    else:
        raw = (
            f"{symbol}|{period}|{pattern}|{detail.get('left_time')}|"
            f"{detail.get('head_time')}|{detail.get('right_time')}|{detail.get('head')}"
        )
    return "a_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:14]


def _depth(p_head: float, neck1: float, neck2: float) -> float:
    d = abs(p_head - (neck1 + neck2) / 2.0)
    return d if d > 1e-9 else 1e-9


def shape_features(c: dict[str, Any]) -> np.ndarray:
    """7 维特征：头突出度 / 双肩对称度 / 舒展度 / 颈线斜率 / 右肩缺口 / 前置趋势 / 量能匹配。

    缺失项给 0（不臆造）。颈线斜率依赖 neck1/neck2 两个价位——我们现有 detail 没单独存，
    v1 默认 0，后续可在 add 时手动补或用 bar 重算。
    """
    ls = float(c.get("p_ls") or 0)
    head = float(c.get("p_head") or 0)
    rs = float(c.get("p_rs") or 0)
    n1 = float(c.get("p_neck1") or c.get("p_neck2") or 0)
    n2 = float(c.get("p_neck2") or c.get("p_neck1") or 0)
    span = int(c.get("bar_span") or 0)
    depth = _depth(head, n1, n2)

    head_prom = (head - max(ls, rs)) / depth if depth else 0.0
    sym = 1.0 - (abs(ls - rs) / max(ls, rs)) if max(ls, rs) else 0.0
    spread = math.log1p(max(span, 0)) / 3.0
    neck_slope = (n2 - n1) / depth if depth else 0.0
    gap_ratio = (head - rs) / depth if depth else 0.0
    pre_trend = float(c.get("pre_trend") or 0.0)
    vol_score = float(c.get("vol_score") or 0.0)
    return np.array(
        [head_prom, sym, spread, neck_slope, gap_ratio, pre_trend, vol_score],
        dtype=float,
    )


def case_from_detail(
    detail: dict[str, Any],
    symbol: str,
    period: str,
    *,
    img_path: str = "",
    pre_trend: float = 0.0,
    vol_score: float = 0.0,
) -> dict[str, Any]:
    """把检测 detail → 判例外壳。detail 字段见 strategies/head_shoulders.py。

    detail 无左右颈单独价位，用存下来的 neck 充当 neck1/neck2（斜率 0）。
    bar_span 用 right_idx-left_idx+1。
    """
    side = str(detail.get("side") or "")
    kind = str(detail.get("pattern_kind") or "")
    if kind.startswith("三重"):
        pattern = "triple_top" if side == "short" else "triple_bottom"
    else:
        pattern = "hs_top" if side == "short" else "hs_bottom"

    p_ls = float(detail.get("left") or 0)
    p_head = float(detail.get("head") or 0)
    p_rs = float(detail.get("right") or 0)
    neck = float(detail.get("neck") or 0)
    li = detail.get("left_idx")
    ri = detail.get("right_idx")
    span = (int(ri) - int(li) + 1) if (li is not None and ri is not None) else 0

    case = {
        "id": _case_id(symbol, period, pattern, detail),
        "symbol": symbol,
        "period": period,
        "pattern": pattern,
        "p_ls": p_ls,
        "p_head": p_head,
        "p_rs": p_rs,
        "p_neck1": neck,
        "p_neck2": neck,
        "bar_span": span,
        "pre_trend": pre_trend,
        "vol_score": vol_score,
        "img_path": img_path,
    }
    case["feat"] = shape_features(case).tolist()
    return case