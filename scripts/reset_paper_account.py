"""一次性：模拟盘账本重置到干净基线（现金 50000、清空持仓/流水），并平掉 TqKq 快期模拟持仓。

⚠ 必须**先停 monitor**，否则运行中的进程会用旧持仓覆盖 / 把仓位重新对账回 TqKq：
    docker compose stop futures-monitor

用法（在 /opt/futures_quant 下，先 git pull 拿到本脚本）：

    # 1) 看现状（只读，不开 TqKq、不下单）：
    docker run --rm --env-file .env -v $PWD:/app futures-quant-api \
        python -u scripts/reset_paper_account.py

    # 2) 确认后真执行（平 TqKq 仓 → 备份两表 → cash 回 50000 → 清空 paper_trade）：
    docker run --rm --env-file .env -v $PWD:/app futures-quant-api \
        python -u scripts/reset_paper_account.py --yes

旧数据不删：先复制到 `paper_account_bak_<ts>` / `paper_trade_bak_<ts>`，可随时回滚。
顺序：先平 TqKq，平不干净就中止（不重置 DB），保证 MySQL 与 TqKq 不会对不上。
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from core.kline_store import connect  # noqa: E402
from core.paper_trade import INITIAL_CASH  # noqa: E402


def _show_state(conn) -> None:
    cur = conn.cursor()
    try:
        cur.execute("SELECT initial_cash, cash FROM paper_account WHERE id=1")
        row = cur.fetchone()
        print(f"paper_account: initial={row[0] if row else '无'} cash={row[1] if row else '无'}")
        cur.execute("SELECT status, COUNT(*) FROM paper_trade GROUP BY status")
        print("paper_trade:", dict(cur.fetchall()))
        cur.execute(
            "SELECT symbol, duration_sec, side, lots, kind FROM paper_trade "
            "WHERE status='open'"
        )
        opens = cur.fetchall()
        if opens:
            print("在持仓位:")
            for r in opens:
                print(f"  {r[0]} {r[1]}s {r[2]} x{r[3]} ({r[4]})")
        else:
            print("在持仓位: 无")
    finally:
        cur.close()


def _iter_positions(pos_all):
    """兼容 TqSdk get_position() 返回 DataFrame 或 dict 两种形态。"""
    if hasattr(pos_all, "iterrows"):
        for sym, row in pos_all.iterrows():
            yield str(sym), int(row.get("pos_long", 0)), int(row.get("pos_short", 0))
    else:
        for sym, row in pos_all.items():
            yield str(sym), int(row.get("pos_long", 0)), int(row.get("pos_short", 0))


def flatten_tq() -> bool:
    from tqsdk import TargetPosTask, TqApi, TqAuth, TqKq

    cfg = load_settings()
    api = TqApi(account=TqKq(), auth=TqAuth(cfg.auth.user, cfg.auth.password))
    try:
        targets: set[str] = set()
        for sym, long_, short_ in _iter_positions(api.get_position()):
            net = long_ - short_
            if net == 0:
                continue
            print(f"  平 TqKq {sym} 净{net}（多{long_}/空{short_}）")
            task = TargetPosTask(api, sym, support_open_min_volume=sym.startswith("CZCE."))
            task.set_target_volume(0)
            targets.add(sym)
        if not targets:
            print("  TqKq 空仓，无需平")
            return True
        deadline = time.time() + 120
        while time.time() < deadline:
            api.wait_update()
            left = [
                (s, long_, short_)
                for s, long_, short_ in _iter_positions(api.get_position())
                if s in targets and (long_ - short_) != 0
            ]
            if not left:
                print("  TqKq 已全部平掉")
                return True
        left = [
            (s, long_, short_)
            for s, long_, short_ in _iter_positions(api.get_position())
            if s in targets and (long_ - short_) != 0
        ]
        print("  ⚠ 120s 内未全部平掉，剩余:", left)
        return False
    finally:
        api.close()


def reset_db(conn) -> None:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    cur = conn.cursor()
    try:
        for tbl in ("paper_account", "paper_trade"):
            bak = f"{tbl}_bak_{ts}"
            cur.execute(f"CREATE TABLE `{bak}` LIKE `{tbl}`")
            cur.execute(f"INSERT INTO `{bak}` SELECT * FROM `{tbl}`")
            print(f"  备份 {tbl} -> {bak}")
        cur.execute(
            "UPDATE paper_account SET initial_cash=%s, cash=%s WHERE id=1",
            (INITIAL_CASH, INITIAL_CASH),
        )
        if cur.rowcount == 0:
            cur.execute(
                "INSERT INTO paper_account (id, initial_cash, cash) VALUES (1,%s,%s)",
                (INITIAL_CASH, INITIAL_CASH),
            )
        cur.execute("DELETE FROM paper_trade")
        cleared = cur.rowcount
        conn.commit()
        print(f"  已重置: initial_cash=cash={INITIAL_CASH:.0f}，清空 paper_trade {cleared} 行")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="真执行（默认只显示现状）")
    args = ap.parse_args()

    conn = connect()
    try:
        print("== 当前模拟盘 ==")
        _show_state(conn)
        if not args.yes:
            print("\n[DRY-RUN] 未修改任何东西。确认无误后加 --yes 执行。")
            print("  将做：平掉 TqKq 全部持仓 → 备份两表 → initial_cash/cash 回 50000 → 清空 paper_trade")
            print("  ⚠ 执行前务必已 docker compose stop futures-monitor")
            return
        print("\n== 平 TqKq 快期模拟持仓 ==")
        if not flatten_tq():
            print("TqKq 未平净，已中止 DB 重置（保持两边一致）。人工处理后再重试。")
            return
        print("\n== 重置 MySQL 账本 ==")
        reset_db(conn)
        print("\n完成：账本已回干净基线。现在 docker compose up -d 重建容器即可从 50000 重开。")
    finally:
        conn.close()


if __name__ == "__main__":
    main()