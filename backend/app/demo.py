"""Sample trades for the results pages, so the dashboard can be seen with something in it: the Strategy
Lab (each strategy's own account) and Performance (the paper account).

    python -m app.demo            # add them (replaces an earlier set)
    python -m app.demo --clear    # remove them

Made-up `demo_*` strategies only, closed trades only, so no real strategy's record, account or open slot
is touched and no exit ever runs on them. The paper set also leaves the account's sizing alone: every
trade closed 4.75 to 30 days ago (the losing-day rule reads the last three) and the run ends at its own
high (so it adds no drawdown). Lab ids start with `demo:`, paper ones with `demo-`; `--clear` deletes
exactly those.
"""

from __future__ import annotations

import argparse
import math
import random
import time
from typing import Any

from sqlmodel import col, delete, select

from app.config import get_config
from app.core.db import init_db, session
from app.core.models import LabTrade, Leg, Structure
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


PAPER = [  # name, kind, win rate, trades
    ("demo_trend_breakout", "perp", 0.50, 22),
    ("demo_range_fade", "perp", 0.55, 18),
    ("demo_iron_condor", "condor", 0.80, 16),
    ("demo_long_call", "call", 0.35, 10),
]


def _paper(rng: random.Random, s: Settings, now: float) -> list[tuple[Structure, list[Leg]]]:
    """Closed paper structures as the trading service records them, P&L = entry cash + exit cash - fees."""
    draft = []
    for name, kind, win_rate, count in PAPER:
        for _ in range(count):
            draft.append((now - rng.uniform(6, 30) * DAY, name, kind, rng.random() < win_rate))  # closed by 4.75 days ago at the latest
    out: list[tuple[Structure, list[Leg]]] = []
    run = peak = 0.0
    for i, (opened, name, kind, won) in enumerate(sorted(draft)):
        out.append(_structure(i, opened, name, kind, won, rng, s))
        run += out[-1][0].pnl or 0.0
        peak = max(peak, run)
    if run < peak:  # end at the run's high: the set adds no drawdown to the account's sizing
        out.append(_structure(len(out), now - 6 * DAY, "demo_trend_breakout", "perp", True, rng, s, need=peak - run + 0.5))
    return out


def _structure(i: int, opened: float, name: str, kind: str, won: bool, rng: random.Random, s: Settings,
               need: float = 0.0) -> tuple[Structure, list[Leg]]:
    sid, risk = f"demo-{i}", s.paper_starting_balance * s.risk_per_trade_pct / 100
    common = {"id": sid, "broker": "paper", "strategy": name, "source": "auto", "status": "closed", "take_profit_pct": 50.0,
              "stop_loss_pct": 100.0, "opened_at": opened, "request_id": sid}
    if kind == "perp":
        underlying = rng.choice(["BTC", "ETH"])
        cv, side = CONTRACT[underlying], rng.choice([1, -1])
        entry = PRICE[underlying] * rng.uniform(0.95, 1.05)
        stop_dist = entry * rng.uniform(0.006, 0.012)
        qty = max(1, math.floor(risk / (stop_dist * cv)))
        fees = round(2 * 0.0005 * 1.18 * entry * qty * cv, 4)
        r = (need + fees) / (qty * stop_dist * cv) if need else (rng.uniform(1.2, 2.4) if won else -rng.uniform(0.9, 1.05))
        exit_ = entry + side * r * stop_dist
        closed = opened + rng.uniform(1, 10) * 3600
        st = Structure(**common, underlying=underlying, expiry=opened + 24 * 3600, qty=qty, entry_spot=round(entry, 2),
                       exit_spot=round(exit_, 2), entry_cash=round(-side * entry * qty * cv, 6), exit_cash=round(side * exit_ * qty * cv, 6),
                       fees=fees, max_loss=round(stop_dist * qty * cv, 4), margin=round(entry * qty * cv / s.paper_leverage, 4),
                       closed_at=closed, close_reason="target reached" if r >= 1.2 else "stop loss: the mark crossed the stop",
                       stop_price=round(entry - side * stop_dist, 2), initial_stop=round(entry - side * stop_dist, 2),
                       target_price=round(entry + side * 2 * stop_dist, 2), reason=WHY[name].format(d=rng.uniform(40, 400) * side, s=0))
        legs = [Leg(structure_id=sid, idx=0, symbol=f"{underlying}USD", kind="perp", strike=0, side="buy" if side > 0 else "sell", size=qty,
                    contract_value=cv, entry_price=round(entry, 2), exit_price=round(exit_, 2), entry_fee=fees / 2, exit_fee=fees / 2)]
    else:
        spot, closed = PRICE["BTC"] * rng.uniform(0.95, 1.05), opened + rng.uniform(8, 30) * 3600
        k = round(spot / 1000) * 1000
        if kind == "condor":  # sell the 2k wings' inside strikes, buy 1k further out: a credit, held to settlement
            credit, width = rng.uniform(0.25, 0.4), 1.0  # per lot, in dollars (0.001 BTC a contract)
            qty = max(1, math.floor(risk / (width - credit)))
            entry_cash, exit_cash = credit * qty, 0.0 if won else -width * qty * rng.uniform(0.5, 1.0)
            strikes = [(k - 3000, "put", "buy", 120.0), (k - 2000, "put", "sell", 300.0), (k + 2000, "call", "sell", 290.0), (k + 3000, "call", "buy", 110.0)]
            max_loss, reason = (width - credit) * qty, f"settled at expiry on {spot * rng.uniform(0.98, 1.02):,.2f}"
        else:  # a bought call: doubled and taken, or expired worthless
            premium = rng.uniform(0.4, 0.8)
            qty = max(1, math.floor(risk / premium))
            entry_cash, exit_cash = -premium * qty, (2 * premium * qty if won else 0.0)
            strikes = [(k + 1000, "call", "buy", premium * 1000)]
            max_loss, reason = premium * qty, "take profit: 100% of the premium" if won else "settled at expiry: expired worthless"
        fees = round(0.02 * qty * len(strikes), 4)
        st = Structure(**common, underlying="BTC", expiry=closed, qty=qty, entry_spot=round(spot, 2), exit_spot=round(spot * rng.uniform(0.98, 1.02), 2),
                       entry_cash=round(entry_cash, 6), exit_cash=round(exit_cash, 6), fees=fees, max_loss=round(max_loss, 4),
                       margin=round(max_loss, 4), closed_at=closed, close_reason=reason, reason=WHY[name].format(d=0, s=rng.randint(60, 90)))
        legs = [Leg(structure_id=sid, idx=n, symbol=f"{kd[0].upper()}-BTC-{strike:.0f}", kind=kd, strike=strike, side=sd, size=qty,
                    contract_value=0.001, entry_price=round(px, 2), exit_price=0.0, entry_fee=fees / len(strikes) / 2, exit_fee=fees / len(strikes) / 2)
                for n, (strike, kd, sd, px) in enumerate(strikes)]
    st.pnl = round(st.entry_cash + st.exit_cash - st.fees, 6)
    return st, legs


def seed() -> tuple[int, int]:
    """Both sets, replacing an earlier one: (lab trades, paper structures)."""
    s, now = Settings(), time.time()
    rng = random.Random(29)  # noqa: S311  the same sample every time, not a secret
    lab: list[Any] = []
    for spec in SPECS:
        lab += _trades(*spec, rng, s, now)
    paper = _paper(rng, s, now)
    clear()
    with session() as db:
        db.add_all(lab)
        db.add_all([st for st, _ in paper])
        db.flush()
        db.add_all([leg for _, legs in paper for leg in legs])
        db.commit()
    return len(lab), len(paper)


def clear() -> int:
    with session() as db:
        ids = list(db.exec(select(Structure.id).where(col(Structure.id).startswith("demo-"))).all())
        db.exec(delete(Leg).where(col(Leg.structure_id).in_(ids)))  # type: ignore[call-overload]
        db.exec(delete(Structure).where(col(Structure.id).in_(ids)))  # type: ignore[call-overload]
        removed = db.exec(delete(LabTrade).where(col(LabTrade.id).startswith("demo:"))).rowcount  # type: ignore[call-overload]
        db.commit()
    return int(removed) + len(ids)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--clear", action="store_true", help="remove the sample trades instead of adding them")
    args = parser.parse_args()
    init_db(get_config().db_path)
    if args.clear:
        print(f"removed {clear()} sample trades")
    else:
        lab, paper = seed()
        print(f"added {lab} lab trades and {paper} paper trades: open the Strategy Lab and Performance pages")


if __name__ == "__main__":
    main()
