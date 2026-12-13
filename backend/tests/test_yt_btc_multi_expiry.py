"""The multi-expiry structure: which expiries and strikes it resolves, when it may enter and must leave,
and its whole life on the paper broker — entry, marks, the forced exit an hour before the daily expiry —
plus the engine rules it relies on (a time exit, no take profit, a lot cap, a leg of a later expiry)."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from sqlmodel import select

from app.backtest.options import Held, _exit
from app.core.db import session
from app.core.models import Leg, Structure, TradeCandle
from app.errors import Refused
from app.settings import StrategyConfig
from app.strategies import registry
from app.strategies.yt_btc_multi_expiry import MultiExpiryParams, YtBtcMultiExpiry, resolve_expiries, strike_on
from app.trading import track
from app.trading.autotrader import AutoTrader
from app.trading.guard import Guard
from app.trading.service import exit_thresholds
from tests.test_trading import Recording

H = 3600
NAME = "yt_btc_multi_expiry"


# -- the pure resolvers ---------------------------------------------------------------------------


def test_the_daily_and_next_day_expiry_are_resolved_inside_the_entry_window_only() -> None:
    now = 1_800_000_000.0
    listed = [now + 4.5 * H, now + 28.5 * H, now + 52.5 * H, now + 100 * H]  # today's, tomorrow's, the day after, a weekly
    found = resolve_expiries(listed, now, 4.0, 5.0)
    assert found is not None and (found.daily, found.next_day) == (now + 4.5 * H, now + 28.5 * H)
    assert resolve_expiries(listed, now, 4.6, 5.0) is None  # the daily expiry is nearer than the window opens
    assert resolve_expiries([now + 3 * H, now + 27 * H], now, 4.0, 5.0) is None  # too late: the next expiry is not "the daily"
    assert resolve_expiries([now + 10 * H, now + 34 * H], now, 4.0, 5.0) is None  # too early
    assert resolve_expiries([now + 4.5 * H, now + 10 * H], now, 4.0, 5.0) is None  # nothing about a day after it
    near24 = resolve_expiries([now + 4.5 * H, now + 26.5 * H, now + 29.0 * H], now, 4.0, 5.0)
    assert near24 is not None and near24.next_day == now + 29.0 * H  # 24.5 h after beats 22 h after
    assert resolve_expiries([], now, 4.0, 5.0) is None


def test_a_strike_is_rounded_to_the_step_and_must_be_listed() -> None:
    from tests.conftest import load_quotes

    quotes = load_quotes(hours=4.5)
    assert strike_on(quotes, "call", 81_380.0, 200.0) is not None and strike_on(quotes, "call", 81_380.0, 200.0).strike == 81_400.0  # type: ignore[union-attr]
    assert strike_on(quotes, "put", 79_390.0, 200.0).strike == 79_400.0  # type: ignore[union-attr]
    assert strike_on(quotes, "call", 90_000.0, 200.0) is None  # not listed: the caller refuses


def test_the_exit_has_to_come_after_the_entry_window_and_the_underlying_must_exist() -> None:
    assert MultiExpiryParams().exit_hours_before_expiry == 1.0 and MultiExpiryParams().entry_hours_before_expiry == 4.5
    with pytest.raises(ValidationError, match="exit must come after"):
        MultiExpiryParams(entry_hours_before_expiry=2.0, entry_window_hours=0.5, exit_hours_before_expiry=1.6)
    with pytest.raises(ValidationError, match="underlying"):
        MultiExpiryParams(underlying="DOGE")


# -- the structure it builds -----------------------------------------------------------------------


def two_expiries(env: Any, hours: float = 4.5) -> tuple[float, float]:
    """The captured chain as today's expiry `hours` away, and a copy of it a day later priced higher (more time)."""
    env.feed.load(hours)
    now = time.time()
    for q in list(env.feed.book.values()):
        day = datetime.fromtimestamp(q.expiry + 86_400, UTC).strftime("%d%m%y")
        symbol = "-".join([*q.symbol.split("-")[:3], day])
        scaled = {k: v * 1.35 if v else v for k, v in (("mark", q.mark), ("bid", q.bid), ("ask", q.ask))}
        env.feed.book[symbol] = replace(q, symbol=symbol, expiry=q.expiry + 86_400, at=now, **scaled)
    daily = min(q.expiry for q in env.feed.book.values())
    return daily, daily + 86_400


def alone(**params: Any) -> dict[str, StrategyConfig]:
    """Every option strategy off but this one."""
    return {n: StrategyConfig(enabled=n == NAME, params=params if n == NAME else {}) for n in registry.names("options")}


def enabled(env: Any, **params: Any) -> AutoTrader:
    env.configure(max_spread_pct=100, risk_per_trade_pct=10, strategies=alone(**params))
    return AutoTrader(env.desk, env.trading, env.settings, env.hub)


def plan_of(env: Any, **params: Any) -> Any:
    env.configure(max_spread_pct=100, strategies=alone(**params))
    daily, _ = two_expiries(env)
    return env.desk.plan("BTC", NAME, daily), daily


def test_it_buys_the_next_day_atm_straddle_and_sells_the_1000_point_daily_strangle(env: Any) -> None:
    plan, daily = plan_of(env)
    centre = min({leg.strike for leg in plan.legs}, key=lambda k: abs(k - env.feed.spot("BTC")))
    by = {(leg.kind, leg.side): leg for leg in plan.legs}
    assert [(leg.side, leg.kind, leg.ratio) for leg in plan.legs] == [("buy", "call", 4), ("buy", "put", 4), ("sell", "call", 3), ("sell", "put", 3)]
    assert by["call", "buy"].strike == by["put", "buy"].strike == centre  # at the money
    assert by["call", "sell"].strike == centre + 1_000 and by["put", "sell"].strike == centre - 1_000
    assert by["call", "buy"].expiry == by["put", "buy"].expiry == daily + 86_400  # the longs a day later
    assert by["call", "sell"].expiry == by["put", "sell"].expiry == plan.expiry == daily
    assert plan.exit_at == daily - 3_600 and plan.take_profit_pct == 0 and plan.max_qty == 1  # out an hour before; no take profit; one set


async def test_the_risk_is_the_debit_because_every_short_is_covered_by_a_longer_long(env: Any) -> None:
    plan, _ = plan_of(env)
    a = await env.desk.assess(plan, 1)
    assert a["ok"] and {c["name"] for c in a["checks"] if c["required"]} == {"liquidity", "risk"}
    debit = -a["analysis"]["net_premium"]
    assert debit > 0 and a["analysis"]["max_loss"] == pytest.approx(debit, rel=1e-6)  # it can lose what it cost, no more


def test_a_missing_strike_or_an_unpriced_leg_is_refused_with_the_contract_named(env: Any) -> None:
    plan, daily = plan_of(env)
    short_put = next(leg for leg in plan.legs if leg.side == "sell" and leg.kind == "put")
    del env.feed.book[short_put.symbol]
    with pytest.raises(Refused, match="no put listed at"):
        env.desk.plan("BTC", NAME, daily)
    daily, _ = two_expiries(env)
    for sym, q in list(env.feed.book.items()):  # no next-day call has a price: there is no ATM pair to buy
        if q.expiry == daily + 86_400 and q.kind == "call":
            env.feed.book[sym] = replace(q, mark=None, bid=None, ask=None)
    with pytest.raises(Refused, match="no priced ATM call and put"):
        env.desk.plan("BTC", NAME, daily)


def test_outside_the_entry_window_the_strategy_has_no_expiry_to_trade(env: Any) -> None:
    env.configure(max_spread_pct=100)
    two_expiries(env, hours=7.0)  # the daily expiry is 7 h away: too early
    plugin = YtBtcMultiExpiry()
    ctx = env.desk.option_context("BTC", env.desk.option_fee("BTC"))
    assert plugin.expiry(ctx) is None and "before a daily expiry" in plugin.expiry_note()
    two_expiries(env, hours=4.5)
    ctx = env.desk.option_context("BTC", env.desk.option_fee("BTC"))
    assert plugin.expiry(ctx) == min(q.expiry for q in env.feed.book.values())
    assert YtBtcMultiExpiry({"underlying": "ETH"}).expiry(ctx) is None  # the strategy's own underlying only


# -- its life on the paper broker ------------------------------------------------------------------


def held() -> list[Structure]:
    with session() as s:
        return list(s.exec(select(Structure).where(Structure.status == "open")).all())


async def test_entry_then_marks_then_a_forced_exit_before_the_daily_expiry(env: Any) -> None:
    two_expiries(env)
    auto = enabled(env)
    d = await auto.decide("BTC", ["paper"])
    assert d["action"] == "open" and d["strategy"] == NAME, d["reason"]
    [st] = held()
    assert st.exit_at == st.expiry - 3_600 and st.take_profit_pct == 0 and st.qty == 1  # one set: exactly 4 / 4 / 3 / 3
    with session() as s:
        legs = list(s.exec(select(Leg).where(Leg.structure_id == st.id).order_by(Leg.idx)).all())
    assert [(leg.side, leg.kind, leg.size) for leg in legs] == [("buy", "call", 4), ("buy", "put", 4), ("sell", "call", 3), ("sell", "put", 3)]
    assert all(leg.entry_price for leg in legs) and [bool(leg.expiry) for leg in legs] == [True, True, False, False]  # only the later-dated carry their own
    assert exit_thresholds(st)[0] is None and exit_thresholds(st)[1] == pytest.approx(st.entry_cash * st.stop_loss_pct / 100)  # no take profit; the stop is the debit

    again = await auto.decide("BTC", ["paper"])  # the next scheduler tick: no second entry
    assert len(held()) == 1 and "automatic BTC position" in str(again["candidates"])

    guard = Guard(env.trading, env.settings, env.hub)
    await guard.check_structures()
    [marked] = held()
    assert marked.mark_pnl is not None  # before the exit time the guard only marks it
    assert track.read(st.id)["candles"]

    with session() as s:  # the clock reaches the exit time (the expiry itself is still ahead)
        row = s.get(Structure, st.id)
        row.exit_at = time.time() - 1
        s.add(row)
        s.commit()
    await guard.check_structures()
    done = env.trading.structure(st.id)
    assert done["status"] == "closed" and done["close_reason"].startswith("time exit")
    assert all(leg["exit_price"] is not None for leg in done["legs"])
    assert done["pnl"] == pytest.approx(done["entry_cash"] + done["exit_cash"] - done["fees"])
    closes = [o for o in reversed(env.trading.orders()) if o["purpose"] == "close"]  # oldest first
    assert [o["side"] for o in closes] == ["buy", "buy", "sell", "sell"]  # the shorts are bought back first
    assert track.read(st.id)["stats"]["now"]["pnl"] == pytest.approx(done["pnl"])


async def test_a_leg_that_cannot_be_sold_unwinds_the_whole_entry(env: Any) -> None:
    two_expiries(env)
    env.brokers["paper"] = Recording(env.paper, fail=lambda o: o.side == "sell" and not o.reduce_only)
    d = await enabled(env).decide("BTC", ["paper"])
    assert d["action"] == "skip" or not held()  # the longs filled first, the short was rejected: nothing is left open
    with session() as s:
        [st] = s.exec(select(Structure)).all()
        legs = list(s.exec(select(Leg).where(Leg.structure_id == st.id)).all())
    assert st.status == "failed" and all(leg.entry_price is None or leg.exit_price is not None for leg in legs)


async def test_the_circuit_breaker_closes_it_at_the_limit_not_only_at_the_whole_debit(env: Any) -> None:
    two_expiries(env)
    await enabled(env, max_loss_limit_pct=30).decide("BTC", ["paper"])
    [st] = held()
    assert st.stop_loss_pct == 30 and exit_thresholds(st)[1] == pytest.approx(-0.3 * -st.entry_cash)


async def test_a_structure_with_no_take_profit_can_have_its_stop_edited_and_a_tiny_take_profit_is_still_refused(env: Any) -> None:
    two_expiries(env)
    await enabled(env).decide("BTC", ["paper"])
    [st] = held()
    view = await env.trading.update_exits(st.id, 0, 40)  # 0 is "none", not a take profit of nothing
    assert view["take_profit_pct"] == 0 and view["stop_loss_pct"] == 40 and view["take_profit_usd"] is None
    with pytest.raises(Refused, match="take profit must be 0"):
        await env.trading.update_exits(st.id, 3, 40)


async def test_the_lot_cap_keeps_it_to_one_set_however_much_risk_is_allowed(env: Any) -> None:
    two_expiries(env)
    await enabled(env, max_sets=2).decide("BTC", ["paper"])
    [two] = held()
    assert two.qty == 2  # raised on purpose: two sets, 8 / 8 / 6 / 6
    await env.trading.close(two.id, "test")
    env.paper.reset()
    two_expiries(env)
    await enabled(env).decide("BTC", ["paper"])
    assert held()[0].qty == 1  # the default is one set even with room for more


async def test_a_leg_of_a_later_expiry_is_closed_at_the_market_not_settled_at_intrinsic(env: Any) -> None:
    two_expiries(env)
    await enabled(env).decide("BTC", ["paper"])
    [st] = held()
    with session() as s:  # the daily expiry has passed while the engine was down: only the shorts have expired
        row = s.get(Structure, st.id)
        row.expiry, row.exit_at = time.time() - 60, None
        s.add(row)
        s.commit()
    await Guard(env.trading, env.settings, env.hub).check_structures()
    done = env.trading.structure(st.id)
    assert done["status"] == "closed" and done["close_reason"].startswith("settled at expiry")
    spot = env.feed.spot("BTC")
    for leg in done["legs"]:
        intrinsic = max(0.0, spot - leg["strike"]) if leg["kind"] == "call" else max(0.0, leg["strike"] - spot)
        if leg["side"] == "sell":
            assert leg["exit_price"] == pytest.approx(intrinsic)  # the expired shorts settled on the index
        else:
            assert leg["exit_price"] > intrinsic  # the longs still have time value: sold at the bid, not at intrinsic


# -- the replay ------------------------------------------------------------------------------------


def test_the_replay_closes_it_at_the_exit_time_on_the_book_of_all_four_legs_with_their_lot_ratios() -> None:
    legs = [
        {"symbol": "L-C", "kind": "call", "strike": 100.0, "side": "buy", "price": 10.0, "ratio": 4, "contract_value": 0.001},
        {"symbol": "L-P", "kind": "put", "strike": 100.0, "side": "buy", "price": 10.0, "ratio": 4, "contract_value": 0.001},
        {"symbol": "S-C", "kind": "call", "strike": 110.0, "side": "sell", "price": 2.0, "ratio": 3, "contract_value": 0.001},
        {"symbol": "S-P", "kind": "put", "strike": 90.0, "side": "sell", "price": 2.0, "ratio": 3, "contract_value": 0.001},
    ]
    h = Held(strategy=NAME, opened=0.0, expiry=10_000.0, legs=legs, worst=1.0, fees=0.0, settle=False, edge=0.0, exit_at=9_000.0, take_profit_pct=0.0)
    rows = [{"symbol": "L-C", "bid": 12.0, "ask": 13.0}, {"symbol": "L-P", "bid": 11.0, "ask": 12.0},
            {"symbol": "S-C", "bid": 1.0, "ask": 1.5}, {"symbol": "S-P", "bid": 1.0, "ask": 1.5}]
    assert _exit(h, 8_000.0, rows) is None  # before the exit time, and with no take profit, it stays
    pnl, why = _exit(h, 9_000.0, rows) or (0.0, "")
    assert why == "time exit"
    bought = 0.001 * (4 * 10 + 4 * 10 - 3 * 2 - 3 * 2)  # the debit at the entry prices
    now = 0.001 * (4 * 12 + 4 * 11 - 3 * 1.5 - 3 * 1.5)  # closing: bids for the longs, asks for the shorts
    assert pnl == pytest.approx(now - bought)
    assert _exit(h, 9_000.0, rows[:2]) is None  # a leg with no price is never decided on


async def test_the_state_it_keeps_is_the_trades_track_from_fill_to_fill(env: Any) -> None:
    two_expiries(env)
    await enabled(env).decide("BTC", ["paper"])
    [st] = held()
    with session() as s:
        first = s.exec(select(TradeCandle).where(TradeCandle.structure_id == st.id)).all()
    assert first and first[0].open == st.entry_spot  # the entry is the first point of the track
