"""What the desk did and why, read back from the database: every closed trade by strategy and by how it
left (stop, trailing stop, target, time), with the most each one showed in profit on the way (its track),
and every option cycle that reached a broker by what stopped each strategy. Read only.

    cd backend && ../.venv/bin/python -m app.review --days 7
    docker compose exec backend python -m app.review --days 7        # on the server
"""

from __future__ import annotations

import argparse
import time
from collections import Counter, defaultdict
from typing import Any

from sqlmodel import col, func, select

from app.config import get_config
from app.core.db import init_db, session
from app.core.models import Decision, Structure, TradeCandle


def exit_kind(reason: str) -> str:
    for prefix, kind in (("trailing stop", "trail"), ("stop loss", "stop"), ("target", "target"), ("take profit", "target"),
                         ("max hold", "time"), ("time exit", "time"), ("expired", "settled"), ("settled", "settled")):
        if reason.startswith(prefix):
            return kind
    return "other"


def trades(since: float) -> list[dict[str, Any]]:
    """Per strategy and exit: count, P&L, fees, mean R, and the mean best R its track showed before it left."""
    with session() as db:
        rows = db.exec(select(Structure).where(Structure.status == "closed", col(Structure.closed_at) >= since)).all()
        best = dict(db.exec(select(TradeCandle.structure_id, func.max(TradeCandle.pnl_high)).group_by(TradeCandle.structure_id)).all())
    groups: dict[tuple[str, str], list[Structure]] = defaultdict(list)
    for st in rows:
        groups[(st.strategy, exit_kind(st.close_reason))].append(st)
    out = []
    for (strategy, kind), sts in sorted(groups.items()):
        risked = [st for st in sts if st.max_loss]
        out.append({
            "strategy": strategy, "exit": kind, "trades": len(sts), "pnl": round(sum(st.pnl or 0.0 for st in sts), 2),
            "fees": round(sum(st.fees for st in sts), 2),
            "mean_r": round(sum((st.pnl or 0.0) / st.max_loss for st in risked) / len(risked), 2) if risked else None,  # type: ignore[operator]
            "best_r": round(sum(best.get(st.id, 0.0) / st.max_loss for st in risked) / len(risked), 2) if risked else None,  # type: ignore[operator]
        })
    return out


def option_cycles(since: float) -> dict[str, Counter[str]]:
    """Per option strategy, what stopped it in each stored cycle ("candidate" when nothing did)."""
    out: dict[str, Counter[str]] = defaultdict(Counter)
    with session() as db:
        for candidates in db.exec(select(Decision.candidates).where(col(Decision.ts) >= since)).all():
            for c in candidates or []:
                status = str(c.get("status") or "")
                key = "score under the bar" if status.startswith("score") else status.split(":")[0] if status.startswith(("no room", "expected")) else status
                out[c["strategy"]][key[:70]] += 1
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--days", type=float, default=7)
    args = parser.parse_args()
    init_db(get_config().db_path)
    since = time.time() - args.days * 86_400
    rows = trades(since)
    print(f"closed trades, last {args.days:g} days: {sum(r['trades'] for r in rows)}, P&L {sum(r['pnl'] for r in rows):+.2f}, "
          f"fees {sum(r['fees'] for r in rows):.2f}")
    print(f"{'strategy':24}{'exit':9}{'trades':>7}{'P&L':>10}{'fees':>8}{'mean R':>8}{'best R':>8}")
    for r in rows:
        print(f"{r['strategy']:24}{r['exit']:9}{r['trades']:>7}{r['pnl']:>+10.2f}{r['fees']:>8.2f}"
              f"{r['mean_r'] if r['mean_r'] is not None else '-':>8}{r['best_r'] if r['best_r'] is not None else '-':>8}")
    print("\noption cycles that reached a broker: what stopped each strategy")
    for strategy, seen in sorted(option_cycles(since).items()):
        print(f"  {strategy:24}" + " | ".join(f"{n} {why}" for why, n in seen.most_common(3)))


if __name__ == "__main__":
    main()
