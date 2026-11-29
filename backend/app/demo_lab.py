"""Sample trades for the Strategy Lab page, so the dashboard can be seen with something in it.

    python -m app.demo_lab            # add them (replaces an earlier set)
    python -m app.demo_lab --clear    # remove them

Five made-up `demo_*` strategies with 30-40 closed trades each over the last 20 days, every one on its
own paper account and sized like the lab sizes (`risk_per_trade_pct` of its equity). They are closed
trades only and carry no real strategy's name, so the lab's exits never touch them and no real
strategy's account or open slot is affected. Ids start with `demo:`; `--clear` deletes exactly those.
"""

from __future__ import annotations

import argparse
import math
import random
import time
from typing import Any

from sqlmodel import col, delete

from app.config import get_config
from app.core.db import init_db, session
from app.core.models import LabTrade
from app.settings import Settings

DAY = 86_400
# name, family, win rate, a win's R, a loss's R, trades
SPECS: list[tuple[str, str, float, float, float, int]] = [
    ("demo_trend_breakout", "perp", 0.50, 2.2, 1.0, 42),  # big wins: a measured edge
    ("demo_range_fade", "perp", 0.56, 1.1, 1.0, 34),  # about break-even
    ("demo_iron_condor", "options", 0.80, 0.30, 1.0, 36),  # many small wins, rare full losses
    ("demo_scalp_losing", "perp", 0.30, 1.0, 1.1, 44),  # loses: costs eat it
    ("demo_long_call", "options", 0.30, 2.4, 1.0, 30),  # a bought option: take profit or lose the premium
]
WHY = {
    "demo_trend_breakout": "closed over yesterday's VAH on stacked buying, delta {d:+,.0f}",
    "demo_range_fade": "rejected at the day's high on absorption; the tape sold into it ({d:+,.0f})",
    "demo_iron_condor": "regime score {s}: inside the last range, ATM IV over realised volatility",
    "demo_scalp_losing": "5m EMA cross on {d:+,.0f} delta",
    "demo_long_call": "regime score {s}: trend day, IV cheap against realised",
}
NOTES = ["the account's pick", "demo_iron_condor scored higher", "no room: paper already holds an automatic BTC position (demo_iron_condor)",
         "lab only: switched to trade on no broker", ""]
CONTRACT = {"BTC": 0.001, "ETH": 0.01}
PRICE = {"BTC": 90_000.0, "ETH": 3_100.0}


def _trades(name: str, family: str, win_rate: float, win_r: float, loss_r: float, count: int, rng: random.Random, s: Settings, now: float) -> list[LabTrade]:
    draft = []
    for i in range(count):
        opened = now - rng.uniform(1.5 * 3600, 20 * DAY)
        hold = rng.uniform(1, 10) * 3600 if family == "perp" else rng.uniform(6, 30) * 3600
        won = rng.random() < win_rate
        r = round(win_r * rng.uniform(0.55, 1.45) if won else -loss_r * rng.uniform(0.9, 1.1), 3)
        draft.append((opened, min(opened + hold, now - 600), r, i))
    out: list[LabTrade] = []
    for opened, closed, r, i in sorted(draft):
        # The account as it stood when this trade opened: the start plus what the trades before it had closed with.
        equity = s.paper_starting_balance + sum(t.r * t.risk_cash for t in out if t.closed_at and t.closed_at <= opened and t.r is not None)
        risk_cash = max(0.0, equity) * s.risk_per_trade_pct / 100
        underlying = rng.choice(["BTC", "ETH"]) if family == "perp" else "BTC"
        direction = rng.choice([1, -1]) if name != "demo_iron_condor" else 0
        row: dict[str, Any] = {
            "id": f"demo:{name}:{i}", "strategy": name, "family": family, "underlying": underlying, "direction": direction,
            "status": "closed", "opened_at": opened, "closed_at": closed, "note": rng.choice(NOTES), "r": r,
            "reason": WHY[name].format(d=rng.uniform(40, 400) * (direction or 1), s=rng.randint(60, 90)),
        }
        if family == "perp":
            entry = PRICE[underlying] * rng.uniform(0.9, 1.1)
            stop_pct = rng.uniform(0.6, 1.2)
            side = direction
            pnl_pct = r * stop_pct
            qty = max(1, math.floor(risk_cash / (entry * stop_pct / 100 * CONTRACT[underlying])))
            row.update(
                symbol=f"{underlying}USD", entry=round(entry, 2), initial_stop=round(entry * (1 - side * stop_pct / 100), 2),
                stop=round(entry * (1 - side * stop_pct / 100), 2), target=round(entry * (1 + side * 2 * stop_pct / 100), 2),
                exit_price=round(entry * (1 + side * pnl_pct / 100), 2), pnl_pct=round(pnl_pct, 3), qty=qty,
                risk_cash=round(qty * entry * stop_pct / 100 * CONTRACT[underlying], 2),
                exit_reason="target" if r >= 1.5 else "trailing stop" if r > 0 else "max hold reached" if r > -0.8 else "stop loss",
            )
        else:
            worst = 0.8  # one lot's worst case, in dollars
            lots = max(1, math.floor(risk_cash / worst))
            credit = name == "demo_iron_condor"
            row.update(
                expiry=closed, worst_case=worst, fees=0.02, settle=credit, qty=lots, risk_cash=round(lots * worst, 2),
                pnl_pct=round(100 * r, 2),
                exit_reason=f"settled at expiry on {PRICE['BTC'] * rng.uniform(0.95, 1.05):,.2f}" if credit else
                ("take profit: 100% of the premium" if r > 0 else "settled at expiry on 88,412.50"),
                legs=[{"symbol": "P-BTC-88000", "kind": "put", "strike": 88_000, "side": "sell", "size": 1, "price": 300.0, "contract_value": 0.001}],
            )
        out.append(LabTrade(**row))
    return out


def seed() -> int:
    s, now = Settings(), time.time()
    rng = random.Random(29)  # noqa: S311  the same sample every time, not a secret
    rows: list[Any] = []
    for spec in SPECS:
        rows += _trades(*spec, rng, s, now)
    with session() as db:
        db.exec(delete(LabTrade).where(col(LabTrade.id).startswith("demo:")))  # type: ignore[call-overload]
        db.add_all(rows)
        db.commit()
    return len(rows)


def clear() -> int:
    with session() as db:
        removed = db.exec(delete(LabTrade).where(col(LabTrade.id).startswith("demo:"))).rowcount  # type: ignore[call-overload]
        db.commit()
    return int(removed)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--clear", action="store_true", help="remove the sample trades instead of adding them")
    args = parser.parse_args()
    init_db(get_config().db_path)
    print(f"removed {clear()} sample trades" if args.clear else f"added {seed()} sample trades: open the Strategy Lab page")


if __name__ == "__main__":
    main()
