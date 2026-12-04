"""命令行入口：python -m pattern_align <cmd> ...

命令：
  init                     建库并显示现有判例数、规则版本
  rules                    打印当前规则手册与版本
  add     --points/--alert-id --label --reason [--golden]
  review  --points/--alert-id [--from-file verdict.json]
  feedback --points/--alert-id --label --reason [--model-first] [--golden]
  import-alerts [--limit N] [--since YYYY-MM-DD]   # 历史告警批量导入为 PENDING
  regression
  list    [--pattern] [--period] [--label]
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from pattern_align import agent, llm
from pattern_align.features import case_from_detail, shape_features
from pattern_align.store import CaseStore


def _case_from_alert(alert_id: str) -> dict[str, Any]:
    from core.alert_store import list_alerts  # 延迟导入，避免无库场景也依赖

    for a in list_alerts(limit=2000, include_superseded=True):
        if a.get("id") != alert_id.strip():
            continue
        extra = a.get("extra") or {}
        detail = extra.get("detail") or {}
        if not detail:
            raise SystemExit(f"告警 {alert_id} 没有 detail 关键点，无法转判例")
        period = extra.get("duration") or str(extra.get("duration_sec", ""))
        img = f"/api/alerts/{a['id']}/chart.png" if a.get("id") else ""
        return case_from_detail(detail, a.get("symbol", ""), period, img_path=img)
    raise SystemExit(f"找不到告警 {alert_id}")


def _case_from_points(path: str) -> dict[str, Any]:
    data = json.loads(open(path, encoding="utf-8").read())
    case = {
        "symbol": data.get("symbol"), "period": data.get("period"),
        "pattern": data.get("pattern"),
        "p_ls": data.get("p_ls"), "p_head": data.get("p_head"), "p_rs": data.get("p_rs"),
        "p_neck1": data.get("p_neck1"), "p_neck2": data.get("p_neck2"),
        "bar_span": data.get("bar_span", 0),
        "pre_trend": data.get("pre_trend", 0.0),
        "vol_score": data.get("vol_score", 0.0),
        "img_path": data.get("img_path", ""),
    }
    case["feat"] = shape_features(case).tolist()
    return case


def _resolve_case(args) -> dict[str, Any]:
    if args.points:
        return _case_from_points(args.points)
    if args.alert_id:
        return _case_from_alert(args.alert_id)
    raise SystemExit("需要 --points <json> 或 --alert-id <id>")


def _import_alerts(store, limit: int, since: str) -> None:
    """把历史告警批量导入为 PENDING 判例（不参与召回），等你逐条 feedback 加结论+理由。

    幂等：已带结论(PASS/REJECT/WEAK)的不会被覆盖；只补 PENDING / 缺的。
    """
    from core.alert_store import list_alerts  # 延迟导入

    alerts = list_alerts(limit=limit, include_superseded=False)
    pend = skipped_no_detail = skipped_labeled = skipped_pending = 0
    seen: set[str] = set()
    for a in alerts:
        if since and str(a.get("bar_time") or "")[:10] < since:
            continue
        extra = a.get("extra") or {}
        detail = extra.get("detail") or {}
        if not detail:
            skipped_no_detail += 1
            continue
        period = extra.get("duration") or str(extra.get("duration_sec", ""))
        img = f"/api/alerts/{a['id']}/chart.png" if a.get("id") else ""
        case = case_from_detail(detail, a.get("symbol", ""), period, img_path=img)
        cid = case["id"]
        if cid in seen:
            continue
        seen.add(cid)
        existing = store.get(cid)
        if existing is not None:
            if existing.get("label") not in (None, "", "PENDING"):
                skipped_labeled += 1
            else:
                skipped_pending += 1
            continue
        store.insert_case(case, label="PENDING", my_reason="")
        pend += 1
    print(f"导入 PENDING {pend} 条 | 跳过(无关键点) {skipped_no_detail} | "
          f"跳过(已审过) {skipped_labeled} | 跳过(已在库) {skipped_pending} | "
          f"库内共 {store.count()} 条")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="pattern_align")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")
    sub.add_parser("rules")
    sub.add_parser("regression")

    p_list = sub.add_parser("list")
    p_list.add_argument("--pattern")
    p_list.add_argument("--period")
    p_list.add_argument("--label")

    p_imp = sub.add_parser("import-alerts")
    p_imp.add_argument("--limit", type=int, default=2000)
    p_imp.add_argument("--since", default="", help="只导入该日期(YYYY-MM-DD)之后的告警，可空")

    p_pend = sub.add_parser("pending")
    p_pend.add_argument("--pattern")
    p_pend.add_argument("--period")
    p_pend.add_argument("--limit", type=int, default=200)

    for name in ("add", "review", "feedback"):
        p = sub.add_parser(name)
        p.add_argument("--points")
        p.add_argument("--alert-id", dest="alert_id")
        if name == "review":
            p.add_argument("--from-file")
        if name == "feedback":
            p.add_argument("--case-id", dest="case_id", help="对已有判例(如pending卡片)直接批注")
        if name in ("add", "feedback"):
            p.add_argument("--label", required=True)
            p.add_argument("--reason", required=True)
            p.add_argument("--model-first", default="")
            p.add_argument("--golden", action="store_true")

    args = ap.parse_args(argv)
    store = CaseStore()
    try:
        if args.cmd == "init":
            print(f"库: {store.path}")
            print(f"规则版本: {store.rule_version()}  判例数: {store.count()}")
        elif args.cmd == "rules":
            print(f"[规则版本 {store.rule_version()}]\n")
            print(store.read_rules())
        elif args.cmd == "list":
            rows = store.query(pattern=args.pattern, period=args.period)
            if args.label:
                rows = [r for r in rows if r.get("label") == args.label]
            for r in rows:
                print(f"{r['id']} | {r['symbol']} {r['period']} {r['pattern']} "
                      f"| {r['label']} | {r['my_reason']}")
            print(f"共 {len(rows)} 条")
        elif args.cmd == "import-alerts":
            _import_alerts(store, args.limit, args.since)
        elif args.cmd == "pending":
            rows = store.query(pattern=args.pattern, period=args.period)
            rows = [r for r in rows if r.get("label") in (None, "", "PENDING")]
            rows.sort(key=lambda r: (r.get("period"), r.get("pattern"), r["id"]))
            for r in rows[: args.limit]:
                img = r.get("img_path") or ""
                g = lambda v: f"{v:g}" if isinstance(v, (int, float)) else "-"  # noqa: E731
                print(f"{r['id']} | {r['symbol']} {r['period']} {r['pattern']} | "
                      f"LS={g(r['p_ls'])} H={g(r['p_head'])} RS={g(r['p_rs'])} "
                      f"颈={g(r['p_neck1'])}/{g(r['p_neck2'])} 跨度={r['bar_span']}"
                      + (f" | 图 {img}" if img else ""))
            print(f"待审 {len(rows)} 条（显示 {min(len(rows), args.limit)}）")
        elif args.cmd == "review":
            case = _resolve_case(args)
            verdict_text = None
            if args.from_file:
                verdict_text = open(args.from_file, encoding="utf-8").read()
            r = agent.review(case, store, verdict_text)
            print(f"召回判例 {len(r['hits'])} 条：")
            for cos, c in r["hits"]:
                print(f"  {cos:.3f}  [{c['id']}] {c['label']}  {c.get('my_reason')}")
            if r["need_input"]:
                print(f"\n[manual 模式] prompt 已写到: {llm.last_prompt_path()}")
                print(f"用豆包/任意模型跑完，把 JSON 存到 {llm.last_verdict_path()}，"
                      f"再 review --from-file {llm.last_verdict_path()}")
            else:
                print("\n模型判决:", json.dumps(r["verdict"], ensure_ascii=False))
        elif args.cmd == "add":
            case = _resolve_case(args)
            cid = store.insert_case(case, label=args.label, my_reason=args.reason,
                                    model_first=args.model_first, golden=args.golden)
            print(f"已入库: {cid}  label={args.label}"
                  + ("  [黄金集]" if args.golden else ""))
        elif args.cmd == "feedback":
            if getattr(args, "case_id", None):
                out = agent.feedback_by_id(
                    store, args.case_id, args.label, args.reason,
                    model_first=args.model_first,
                    golden=True if args.golden else None,
                )
            else:
                case = _resolve_case(args)
                out = agent.feedback(case, store, args.label, args.reason,
                                     model_first=args.model_first, golden=args.golden)
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif args.cmd == "regression":
            print(json.dumps(agent.regression(store), ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()