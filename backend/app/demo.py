"""Two sample trades, with their 5-minute tracks, so the Performance page and a position's detail can
be seen with something in them: a winner that dipped first and then ran, its stop trailed into profit
on the way, and a loser that reversed just short of where trailing starts.

    python -m app.demo            # add them (replaces an earlier set)
    python -m app.demo --clear    # remove them

Made-up `demo_*` strategies only, closed trades only, so no real strategy's record, account or open
slot is touched and no exit ever runs on them. They closed more than 5 days ago, the loser first and
the winner ahead of it, so the account's sizing is left alone too: no red day in the last three and
no drawdown. Their ids start with `demo-`; `--clear` deletes exactly those.
"""

from __future__ import annotations

import argparse
import math
import random
import time
from dataclasses import dataclass

from sqlmodel import col, delete, select

from app.config import get_config
from app.core.db import init_db, session
from app.core.models import Leg, Structure, TradeCandle
from app.settings import Settings
from app.trading import track
from app.trading.service import TRAIL_DISTANCE_R, TRAIL_LOCK, TRAIL_SLIPPAGE, TRAIL_START_R

DAY = 86_400
STEP = 10  # seconds between the reads folded into a track: the guard reads every 5
CONTRACT = {"BTC": 0.001, "ETH": 0.01}
FEE = 0.0005 * 1.18  # the taker fee with India's GST, on notional


@dataclass(frozen=True)
class Spec:
    name: str
    underlying: str
    side: int  # 1 long, -1 short
    entry: float
    stop_pct: float
    days_ago: float  # when it opened
    # (minutes in, R in favour of the trade) waypoints: where the price was, in stop distances from entry
    path: tuple[tuple[int, float], ...]
    exit: str  # "target" or "stop"
    reason: str


SPECS = (  # the loser first: the set ends at its own high
    Spec("demo_range_fade", "ETH", -1, 3_100.0, 1.0, 6.3,
         ((0, 0.0), (30, 0.5), (70, 0.9), (110, 0.4), (150, -0.3), (190, -0.7), (225, -1.0)), "stop",
         "back inside the range after a failed break of the day's high"),
    Spec("demo_trend_breakout", "BTC", 1, 90_000.0, 1.0, 5.4,
         ((0, 0.0), (40, -0.6), (90, -0.3), (150, 0.9), (200, 0.6), (260, 1.6), (300, 1.2), (340, 2.0)), "target",
         "4h close cleared the 55-bar high above the 200 EMA"),
)


def _trade(i: int, spec: Spec, rng: random.Random, s: Settings, now: float) -> tuple[Structure, Leg, list[TradeCandle]]:
    sid, units_each = f"demo-{i}", CONTRACT[spec.underlying]
    side, entry = spec.side, spec.entry
    dist = entry * spec.stop_pct / 100
    qty = max(1, math.floor(s.paper_starting_balance * s.risk_per_trade_pct / 100 / (dist * units_each)))
    units = qty * units_each
    stop, target = entry - side * dist, entry + side * 2 * dist
    exit_ = stop if spec.exit == "stop" else target
    opened = now - spec.days_ago * DAY
    minutes = spec.path[-1][0]
    closed = opened + minutes * 60
    entry_fee, exit_fee = FEE * entry * units, FEE * exit_ * units
    pnl = round(side * (exit_ - entry) * units - entry_fee - exit_fee, 6)

    def r_at(minute: float) -> float:  # the waypoints joined by straight lines, with a little noise
        (m0, r0), (m1, r1) = next((a, b) for a, b in zip(spec.path, spec.path[1:], strict=False) if a[0] <= minute <= b[0])
        return r0 + (r1 - r0) * (minute - m0) / (m1 - m0) + rng.uniform(-0.04, 0.04)

    candles: dict[int, TradeCandle] = {}
    peak_price = entry
    for k in range(minutes * 60 // STEP + 1):
        at = opened + k * STEP
        last = k == minutes * 60 // STEP
        price = entry if k == 0 else exit_ if last else entry + side * r_at(k * STEP / 60) * dist  # the fill in, the level out
        value = pnl if last else side * (price - entry) * units - entry_fee * 2
        peak_price = max(peak_price, price) if side > 0 else min(peak_price, price)
        if not last:
            held_peak = peak_price  # the best the guard saw while it was open: the trail follows this
        t = int(at // track.BUCKET * track.BUCKET)
        candles[t] = track.apply(candles.get(t), sid, closed if last else at, price, value)

    trailed = stop  # the guard's trail (TradingService.trail), from the best price before the exit
    if side * (held_peak - entry) >= TRAIL_START_R * dist:
        even = entry * (1 + side * (2 * FEE + TRAIL_SLIPPAGE))
        wanted = (held_peak - side * TRAIL_DISTANCE_R * dist, even, even + TRAIL_LOCK * (held_peak - even))
        trailed = max(wanted) if side > 0 else min(wanted)

    st = Structure(
        id=sid, broker="paper", underlying=spec.underlying, strategy=spec.name, source="auto", status="closed", expiry=opened + DAY,
        qty=qty, entry_spot=entry, exit_spot=round(exit_, 2), entry_cash=round(-side * entry * units, 6), exit_cash=round(side * exit_ * units, 6),
        fees=round(entry_fee + exit_fee, 6), pnl=pnl, max_loss=round(dist * units + entry_fee + exit_fee, 6),
        max_profit=round(2 * dist * units - entry_fee - exit_fee, 6), margin=round(entry * units / s.paper_leverage, 6),
        take_profit_pct=50.0, stop_loss_pct=100.0, opened_at=opened, closed_at=closed, request_id=sid,
        close_reason="target reached" if spec.exit == "target" else "stop loss: the mark crossed the stop",
        stop_price=round(trailed, 2), initial_stop=round(stop, 2), target_price=round(target, 2), peak_price=round(peak_price, 2), reason=spec.reason,
    )
    leg = Leg(
        structure_id=sid, idx=0, symbol=f"{spec.underlying}USD", kind="perp", strike=0, side="buy" if side > 0 else "sell", size=qty,
        contract_value=units_each, entry_price=entry, exit_price=round(exit_, 2), entry_fee=entry_fee, exit_fee=exit_fee,
    )
    return st, leg, list(candles.values())


def seed() -> int:
    """The sample trades, replacing an earlier set; how many were added."""
    s, now = Settings(), time.time()
    rng = random.Random(29)  # noqa: S311  the same sample every time, not a secret
    trades = [_trade(i, spec, rng, s, now) for i, spec in enumerate(SPECS)]
    clear()
    with session() as db:
        db.add_all([st for st, _, _ in trades])
        db.flush()
        db.add_all([leg for _, leg, _ in trades])
        db.add_all([c for _, _, candles in trades for c in candles])
        db.commit()
    return len(trades)


def clear() -> int:
    with session() as db:
        ids = list(db.exec(select(Structure.id).where(col(Structure.id).startswith("demo-"))).all())
        for table, key in ((TradeCandle, TradeCandle.structure_id), (Leg, Leg.structure_id), (Structure, Structure.id)):
            db.exec(delete(table).where(col(key).in_(ids)))  # type: ignore[call-overload]
        db.commit()
    return len(ids)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--clear", action="store_true", help="remove the sample trades instead of adding them")
    args = parser.parse_args()
    init_db(get_config().db_path)
    if args.clear:
        print(f"removed {clear()} sample trades")
    else:
        print(f"added {seed()} sample trades: open one on the Performance page to see its track")


if __name__ == "__main__":
    main()
