"""对齐 Agent：组 prompt、给判决、反馈入库、提议改规则、Golden 集回归。

红线：模型只能「提议」改规则，绝不自动写 rules.md——必须人确认（见 CLI 的 rules-apply）。
"""

from __future__ import annotations

import json
import re
from typing import Any

from pattern_align import llm
from pattern_align.retriever import retrieve

PROMPT = """你是我的形态复核助手，必须严格按我的判定思路工作。

【我的规则手册（{rules_ver}）】
{rules_md}

【历史判例（按形态相似度召回，越靠前越像；每条都含"我的理由"）】
{cases_block}

【待判形态】
品种 {symbol} | 周期 {period} | 类型 {pattern}
左肩 {p_ls} | 头部 {p_head} | 右肩 {p_rs}
颈点 {p_neck1} → {p_neck2} | 跨度 {bar_span} 根K线

要求：
1. 先判断「肉眼上是不是规整的头肩/三重」，不判断能否开仓（开仓由我的代码规则决定）。
2. 优先参照召回判例里我的理由，尤其是结构相似的。
3. 若触发规则手册里的排除条款，直接 REJECT。
4. 用我的口吻写理由，一眼能看出我为什么这么判。

只输出一个 JSON，不要别的：
{{"verdict":"PASS|REJECT|WEAK","reason":"一句话(我的口吻)","matched_case":"最像的判例ID或null","rule_hit":"命中/违反的规则条目，无则null"}}
"""


def build_cases_block(hits: list[tuple[float, dict]]) -> str:
    if not hits:
        return "（暂无历史判例）"
    lines = []
    for cos, c in hits:
        lines.append(
            f"- [{c['id']}] 相似度{cos:.2f} | {c.get('symbol')} {c.get('period')} "
            f"| 我的结论:{c.get('label')}\n  我的理由:{c.get('my_reason') or '(未记)'}"
        )
    return "\n".join(lines)


def build_prompt(case: dict[str, Any], store, hits: list[tuple[float, dict]]) -> str:
    return PROMPT.format(
        rules_ver=store.rule_version(),
        rules_md=store.read_rules(),
        cases_block=build_cases_block(hits),
        symbol=case.get("symbol", ""),
        period=case.get("period", ""),
        pattern=case.get("pattern", ""),
        p_ls=case.get("p_ls"), p_head=case.get("p_head"), p_rs=case.get("p_rs"),
        p_neck1=case.get("p_neck1"), p_neck2=case.get("p_neck2"),
        bar_span=case.get("bar_span"),
    )


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_verdict(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    m = _JSON_RE.search(text)
    candidates = [m.group(0)] if m else [text]
    for s in candidates:
        try:
            d = json.loads(s)
            if isinstance(d, dict) and "verdict" in d:
                return d
        except json.JSONDecodeError:
            continue
    return None


def review(case: dict[str, Any], store, verdict_text: str | None = None) -> dict[str, Any]:
    """召回判例 + 组 prompt。verdict_text 为空则调 LLM；manual 模式会落盘 prompt 并返回 need_input。"""
    hits = retrieve(store, case, k=5)
    prompt = build_prompt(case, store, hits)
    if verdict_text is None:
        verdict_text = llm.complete(prompt)
    verdict = parse_verdict(verdict_text or "")
    return {"verdict": verdict, "hits": hits, "prompt": prompt,
            "need_input": verdict is None}


def feedback(
    case: dict[str, Any],
    store,
    my_label: str,
    my_reason: str,
    *,
    model_first: str = "",
    golden: bool = False,
) -> dict[str, Any]:
    """你的终审入库。只有「模型与你不一致」时才评估是否需要提议改规则。"""
    cid = store.insert_case(case, label=my_label, my_reason=my_reason,
                            model_first=model_first, golden=golden)
    out: dict[str, Any] = {"case_id": cid, "label": my_label}
    if model_first and model_first != my_label:
        diff = propose_rule_patch(my_reason, store.read_rules())
        if diff:
            out["rule_patch"] = diff
            out["note"] = "规则与你的终审冲突，已给出改动建议；确认后才写入手册并升版本"
    return out


def feedback_by_id(
    store, cid: str, my_label: str, my_reason: str,
    *, model_first: str = "", golden: bool | None = None,
) -> dict[str, Any]:
    """对已存在的判例（如导入的 PENDING 卡片）改结论+理由，不重建点位。"""
    old = store.get(cid)
    if not old:
        raise SystemExit(f"找不到判例 {cid}")
    store.update_label(cid, my_label, my_reason, model_first, golden)
    out: dict[str, Any] = {"case_id": cid, "label": my_label}
    prev_model = model_first or old.get("model_first") or ""
    if prev_model and prev_model != my_label:
        diff = propose_rule_patch(my_reason, store.read_rules())
        if diff:
            out["rule_patch"] = diff
            out["note"] = "规则与你的终审冲突，已给出改动建议；确认后才写入手册并升版本"
    return out


def propose_rule_patch(my_reason: str, rules_md: str) -> str | None:
    """让模型比对「你的理由」与现有手册，给出 diff 或 NONE。manual 模式返回 None。"""
    prompt = (
        "下面是规则手册和一条我的新理由。请判断我的理由是否需要改手册："
        "若需要，用『- 新增排除条款…』或『- 修改阈值 …→…』格式给最小 diff；"
        "若已覆盖，只回复 NONE。\n\n"
        f"【手册】\n{rules_md}\n\n【我的理由】\n{my_reason}\n"
    )
    text = llm.complete(prompt).strip()
    if not text or text.upper().startswith("NONE"):
        return None
    return text


def regression(store) -> dict[str, Any]:
    """用黄金集固定判例跑一遍，看准确率是否掉。manual 模式无法真跑模型，返回 need_backend。"""
    ids = store.golden_ids()
    if not ids:
        return {"ok": True, "note": "黄金集为空，先在入库时加 --golden"}
    ok = 0
    details = []
    for cid in ids:
        c = store.get(cid)
        if not c:
            continue
        case = {**c, "feat": json.loads(c.get("feat_json") or "[]")}
        r = review(case, store)
        v = r.get("verdict")
        if v is None:
            return {"need_backend": True,
                    "note": "manual 模式无法自动回归；设 PATTERN_ALIGN_LLM=openai 再跑"}
        hit = v.get("verdict") == c.get("label")
        ok += int(hit)
        details.append({"id": cid, "want": c.get("label"),
                        "got": v.get("verdict"), "ok": hit})
    return {"ok": True, "accuracy": ok / len(ids), "n": len(ids), "details": details}