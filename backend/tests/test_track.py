"""A trade's track: 5-minute candles of the price it was held through and the P&L it showed, from
the fill that opened it to the fill that closed it."""

from __future__ import annotations

from typing import Any

import pytest
from sqlmodel import select

from app.core.models import TradeCandle
from app.trading import track
from app.trading.guard import Guard

T0 = 1_800_000_000 // 300 * 300  # the start of a candle
PRICE = 80_000.0


def test_reads_fold_into_five_minute_candles_with_the_pnl_high_and_low_and_when() -> None:
    row = None
    for at, price, pnl in ((T0 + 5, 100.0, -1.0), (T0 + 60, 103.0, 4.0), (T0 + 120, 98.0, -3.0), (T0 + 290, 101.0, 1.0)):
        row = track.apply(row, "s", at, price, pnl)
    assert row is not None and row.t == T0
    assert (row.open, row.high, row.low, row.close, row.pnl) == (100.0, 103.0, 98.0, 101.0, 1.0)
    assert (row.pnl_high, row.pnl_high_at, row.pnl_low, row.pnl_low_at) == (4.0, T0 + 60, -3.0, T0 + 120)
    assert track.apply(None, "s", T0 + 300, 101.0, 1.0).t == T0 + 300  # the next read after five minutes opens the next candle


def test_the_summary_says_how_high_and_low_it_went_when_and_what_it_gave_back() -> None:
    a = track.apply(None, "s", T0 + 10, 100.0, -1.0)
    a = track.apply(a, "s", T0 + 100, 103.0, 6.0)
    b = track.apply(None, "s", T0 + 400, 99.0, -4.0)
    b = track.apply(b, "s", T0 + 500, 100.0, 2.0)
    live = track.summarise([a, b], None, 10.0)
    assert live == {
        "peak": {"pnl": 6.0, "r": 0.6, "at": T0 + 100}, "low": {"pnl": -4.0, "r": -0.4, "at": T0 + 400},
        "now": {"pnl": 2.0, "r": 0.2}, "gave_back": 4.0,
    }
    closed = track.summarise([a, b], 5.5, None)  # a closed trade ends at what it booked; no worst case, no R
    assert closed is not None and closed["now"] == {"pnl": 5.5, "r": None} and closed["gave_back"] == 0.5
    assert track.summarise([], None, 10.0) is None


async def test_the_guard_tracks_a_position_from_its_fill_to_its_close(env: Any) -> None:
    env.feed.set_perp(PRICE, bid=PRICE - 0.5, ask=PRICE + 0.5)
    guard = Guard(env.trading, env.settings, env.hub)
    view = await env.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-track-1", "")
    sid = view["id"]
    first = track.read(sid)
    assert len(first["candles"]) == 1 and first["candles"][0]["open"] == view["legs"][0]["entry_price"]  # the fill opens the track
    assert first["stats"]["peak"]["pnl"] == pytest.approx(-view["fees"])  # nothing earned yet: the entry fee

    env.feed.set_perp(80_400, bid=80_399.5, ask=80_400.5)
    await guard.check_structures()
    env.feed.set_perp(80_100, bid=80_099.5, ask=80_100.5)
    await guard.check_structures()
    mid = track.read(sid)
    assert mid["stats"]["peak"]["pnl"] > 0 and mid["stats"]["now"]["pnl"] < mid["stats"]["peak"]["pnl"]  # it went up, then gave some back
    assert mid["candles"][-1]["high"] == 80_400.0 and mid["candles"][-1]["close"] == 80_100.0  # the price read is the mark

    closed = await env.trading.close(sid, "closed from the dashboard")
    done = track.read(sid)
    assert done["stats"]["now"]["pnl"] == closed["pnl"] and done["candles"][-1]["pnl"] == closed["pnl"]  # it ends on what it booked
    assert done["stats"]["peak"]["pnl"] >= mid["stats"]["peak"]["pnl"] and done["stats"]["low"]["pnl"] <= first["stats"]["peak"]["pnl"]
    assert done["interval"] == 300 and done["candles"][-1]["t"] % 300 == 0


def test_the_demo_trades_carry_a_track_that_matches_what_they_booked() -> None:
    from app import demo
    from app.core.db import session
    from app.core.models import Structure

    assert demo.seed() == 2
    with session() as db:
        loser, winner = db.get(Structure, "demo-0"), db.get(Structure, "demo-1")
    assert loser is not None and winner is not None
    lost, won = track.read("demo-0"), track.read("demo-1")
    assert lost["stats"]["peak"]["pnl"] > 0 > lost["stats"]["now"]["pnl"] == loser.pnl  # in profit first, then stopped
    assert won["stats"]["low"]["pnl"] < 0 < won["stats"]["now"]["pnl"] == winner.pnl  # under water first, then the target
    assert won["candles"][0]["open"] == winner.entry_spot and abs(len(won["candles"]) - 340 / 5) <= 1
    assert all(b["t"] - a["t"] == 300 for a, b in zip(won["candles"], won["candles"][1:], strict=False))  # no gap: five minutes, every one
    demo.clear()
    with session() as db:
        assert not db.exec(select(TradeCandle)).all() and not db.exec(select(Structure)).all()


async def test_resetting_the_paper_account_takes_the_tracks_with_it(env: Any) -> None:
    from app.core.db import session

    env.feed.set_perp(PRICE, bid=PRICE - 0.5, ask=PRICE + 0.5)
    view = await env.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-track-reset", "")
    await env.trading.close(view["id"], "closed from the dashboard")
    assert track.read(view["id"])["candles"]
    env.paper.reset()  # foreign keys are on: a track left behind would refuse to let its trade go
    with session() as db:
        assert not db.exec(select(TradeCandle)).all()
