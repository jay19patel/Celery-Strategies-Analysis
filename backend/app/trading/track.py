"""A trade's track: the price it was held through and the P&L it showed, from the fill that opened it
to the one that closed it, in fixed 5-minute candles.

The guard reads every open position every few seconds (`TradingService.valuation`: what closing would
book — bids for longs, asks for shorts, every fee). Each read is folded into the position's current
candle, so the track is the P&L as the account would have seen it, not one worked out afterwards. The
price is the perpetual's mark for a perpetual (the price its stop triggers on) and the underlying's
index for an option structure. Opening and closing each add a point, at the fill.

Each candle keeps the highest and lowest P&L read in it and when, so how high a trade went, how low,
and when, come straight from the rows. A candle is only as fine as the reads: while the engine is down
nothing is recorded, and the chart has a gap. Pure `apply` and `summarise`; `record` and `read` touch
the database.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from sqlmodel import select

from app.core.db import session
from app.core.models import Structure, TradeCandle
from app.errors import NotFound

BUCKET = 300  # seconds in a candle


def apply(row: TradeCandle | None, structure_id: str, at: float, price: float, pnl: float) -> TradeCandle:
    """`row` (the candle `at` falls in, or None) with one more read folded in."""
    if row is None:
        return TradeCandle(
            structure_id=structure_id, t=int(at // BUCKET * BUCKET), open=price, high=price, low=price, close=price,
            pnl=pnl, pnl_high=pnl, pnl_high_at=at, pnl_low=pnl, pnl_low_at=at,
        )
    row.high, row.low, row.close, row.pnl = max(row.high, price), min(row.low, price), price, pnl
    if pnl > row.pnl_high:
        row.pnl_high, row.pnl_high_at = pnl, at
    if pnl < row.pnl_low:
        row.pnl_low, row.pnl_low_at = pnl, at
    return row


def record(structure_id: str, price: float | None, pnl: float | None, at: float | None = None) -> None:
    """One read of an open position. Without a price and a P&L there is nothing to record."""
    if price is None or pnl is None:
        return
    at = time.time() if at is None else at
    with session() as db:
        row = db.get(TradeCandle, (structure_id, int(at // BUCKET * BUCKET)))
        db.add(apply(row, structure_id, at, price, pnl))
        db.commit()


def summarise(rows: Sequence[TradeCandle], final: float | None, risk: float | None) -> dict[str, Any] | None:
    """How high the P&L went, how low, and when; where it is (or ended) and what it gave back from the
    top. `final` is the booked P&L of a closed trade, else the last read; `risk` (the worst case, in
    money) turns each into R."""
    if not rows:
        return None
    top, bottom = max(rows, key=lambda r: r.pnl_high), min(rows, key=lambda r: r.pnl_low)
    now = rows[-1].pnl if final is None else final

    def point(pnl: float, at: float | None = None) -> dict[str, Any]:
        return {"pnl": round(pnl, 6), "r": round(pnl / risk, 2) if risk else None} | ({} if at is None else {"at": at})

    return {
        "peak": point(top.pnl_high, top.pnl_high_at),
        "low": point(bottom.pnl_low, bottom.pnl_low_at),
        "now": point(now),
        "gave_back": round(max(0.0, top.pnl_high - now), 6),
    }


def read(structure_id: str) -> dict[str, Any]:
    """A trade's candles, oldest first, and `summarise` of them."""
    with session() as db:
        st = db.get(Structure, structure_id)
        if st is None:
            raise NotFound(f"no structure {structure_id}")
        rows = list(db.exec(select(TradeCandle).where(TradeCandle.structure_id == structure_id).order_by(TradeCandle.t)).all())
    return {
        "interval": BUCKET,
        "candles": [r.model_dump(exclude={"structure_id", "pnl_high_at", "pnl_low_at"}) for r in rows],
        "stats": summarise(rows, st.pnl if st.status == "closed" else None, st.max_loss),
    }
