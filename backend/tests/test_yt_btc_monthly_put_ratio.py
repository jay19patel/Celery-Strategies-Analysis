"""The monthly put ratio: the DTE entry gate and the three legs it selects, the put-side breakeven, the roll of
leg 1 when price falls to it (and a roll left half done), and the realised P&L across the original and rolled legs."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from sqlmodel import select

import app.strategies.yt_btc_monthly_put_ratio as mod
from app.core.db import session
from app.core.models import Leg, PaperAccount, Structure
from app.errors import Refused
from app.market.options import OptionQuote
from app.options.pricing import bs_price
from app.settings import StrategyConfig
from app.strategies import registry
from app.strategies._options import State
from app.strategies.yt_btc_monthly_put_ratio import (
    PutLeg,
    PutRatioParams,
    YtBtcMonthlyPutRatio,
    breakeven,
    cash_of,
    is_monthly,
    pnl_at,
    put_breakeven,
    resolve_monthlies,
    roll_state,
)
from app.trading.autotrader import AutoTrader
from app.trading.guard import Guard
from tests.test_trading import Recording

NAME = "yt_btc_monthly_put_ratio"
DAY = 86_400
IV = 0.55
CV = 0.001
BIG = 1_000_000.0  # a loss limit out of the way: these tests are about the roll, not the stop


def at(y: int, m: int, d: int) -> float:
    return datetime(y, m, d, 12, tzinfo=UTC).timestamp()


# -- the monthly expiries and the DTE gate ---------------------------------------------------------


def test_a_monthly_expiry_is_the_last_friday_of_its_month() -> None:
    assert is_monthly(at(2026, 12, 25)) and is_monthly(at(2027, 1, 29)) and is_monthly(at(2027, 2, 26))
    assert not is_monthly(at(2026, 12, 18))  # a Friday, but not the last
    assert not is_monthly(at(2026, 12, 24))  # the last week, not a Friday


def test_entry_needs_more_than_25_days_to_the_current_monthly_and_a_next_monthly_listed() -> None:
    listed = [at(2026, 12, 18), at(2026, 12, 25), at(2027, 1, 29), at(2027, 2, 26)]  # a weekly among the monthlies
    found = resolve_monthlies(listed, at(2026, 11, 29), 25)  # 26 days to Dec 25
    assert found is not None and (found.current, found.next) == (at(2026, 12, 25), at(2027, 1, 29))
    assert resolve_monthlies(listed, at(2026, 11, 30), 25) is None  # exactly 25 days: not more than 25
    assert resolve_monthlies(listed, at(2026, 12, 1), 25) is None  # 24
    assert resolve_monthlies([at(2026, 12, 25)], at(2026, 11, 29), 25) is None  # no next monthly to hedge on
    assert resolve_monthlies(listed, at(2026, 12, 26), 25) is not None  # the cycle after: Jan 29 is current (34 days), Feb 26 next


def test_the_parameters_default_to_the_spec_and_refuse_a_leg_inside_the_other_and_an_exit_after_the_entry() -> None:
    p = PutRatioParams()
    assert (p.min_dte_for_entry, p.leg1_qty, p.leg1_otm_offset, p.leg2_qty, p.leg2_otm_offset, p.leg3_qty, p.leg3_itm_offset) == (25, 5, 10_000, 4, 11_000, 1, 2_000)
    assert (p.adjustment_roll_offset, p.breakeven_trigger_buffer, p.max_adjustments) == (5_000, 0, 1)
    with pytest.raises(ValidationError, match="leg2_otm_offset"):
        PutRatioParams(leg1_otm_offset=11_000, leg2_otm_offset=10_000)
    with pytest.raises(ValidationError, match="exit_dte_threshold"):
        PutRatioParams(exit_dte_threshold=26)


# -- a two-month chain ------------------------------------------------------------------------------


@pytest.fixture
def months(monkeypatch: pytest.MonkeyPatch) -> tuple[float, float]:
    """The current monthly 28 days out and the next 56 days out, both taken for monthlies."""
    now = time.time()
    current, nxt = now + 28 * DAY, now + 56 * DAY
    monkeypatch.setattr(mod, "is_monthly", lambda ts: abs(ts - current) < 1 or abs(ts - nxt) < 1)
    return current, nxt


def chain(env: Any, spot: float, months: tuple[float, float], current_days: float | None = None) -> None:
    """BTC options, 1,000 apart, on both expiries, priced by Black-Scholes at `IV`; the perpetual at `spot`."""
    now = time.time()
    env.feed.book.clear()
    for expiry in months if current_days is None else (now + current_days * DAY, months[1]):
        hours = max(expiry - now, 60.0) / 3600
        day = datetime.fromtimestamp(expiry, UTC).strftime("%d%m%y")
        for strike in range(50_000, 104_000, 1_000):
            for kind, tag in (("call", "C"), ("put", "P")):
                mark = max(bs_price(kind, spot, strike, IV, hours), 0.5)
                sym = f"{tag}-BTC-{strike}-{day}"
                env.feed.book[sym] = OptionQuote(
                    symbol=sym, underlying="BTC", kind=kind, strike=float(strike), expiry=expiry, mark=mark, bid=round(mark * 0.97, 4),
                    ask=round(mark * 1.03, 4), bid_size=500.0, ask_size=500.0, iv=IV, delta=None, gamma=None, theta=None, vega=None,
                    oi=100.0, oi_usd=1.0, volume=10.0, turnover_usd=1.0, spot=spot, contract_value=CV, at=now,
                )
    env.feed.set_perp(spot)


async def fund(env: Any, amount: float = 2_000_000.0) -> None:
    await env.paper.account()
    with session() as s:
        acc = s.get(PaperAccount, 1)
        acc.cash = acc.starting_balance = amount
        s.add(acc)
        s.commit()


def alone(**params: Any) -> dict[str, StrategyConfig]:
    return {n: StrategyConfig(enabled=n == NAME, params=params if n == NAME else {}) for n in registry.names("options")}


def trader(env: Any, **params: Any) -> AutoTrader:
    env.configure(max_spread_pct=100, strategies=alone(**({"max_loss_limit": BIG} | params)))
    return AutoTrader(env.desk, env.trading, env.settings, env.hub)


def legs_of(sid: str) -> list[Leg]:
    with session() as s:
        return list(s.exec(select(Leg).where(Leg.structure_id == sid).order_by(Leg.idx, Leg.id)).all())


def structure(sid: str) -> Structure:
    with session() as s:
        st = s.get(Structure, sid)
        assert st is not None
        return st


def held() -> list[Structure]:
    with session() as s:
        return list(s.exec(select(Structure).where(Structure.status == "open")).all())


# -- the three legs ----------------------------------------------------------------------------------


def test_it_sells_5_puts_10000_and_4_puts_11000_below_atm_and_buys_1_put_2000_above_on_the_next_monthly(env: Any, months: tuple[float, float]) -> None:
    chain(env, 80_400.0, months)  # ATM is 80,000
    env.configure(max_spread_pct=100, strategies=alone())
    plan = env.desk.plan("BTC", NAME, months[0])
    assert [(leg.side, leg.kind, leg.strike, leg.ratio, leg.expiry) for leg in plan.legs] == [
        ("sell", "put", 70_000, 5, months[0]), ("sell", "put", 69_000, 4, months[0]), ("buy", "put", 82_000, 1, months[1]),
    ]
    assert plan.expiry == months[0] and plan.exit_at == months[0] - 3 * DAY and plan.max_qty == 1
    chain(env, 80_700.0, months)  # ATM moves to 81,000 and everything with it
    assert [leg.strike for leg in env.desk.plan("BTC", NAME, months[0]).legs] == [71_000, 70_000, 83_000]


def test_the_strategy_waits_out_a_current_monthly_that_is_25_days_or_less_away_and_a_missing_strike_is_named(env: Any, months: tuple[float, float]) -> None:
    env.configure(max_spread_pct=100)
    plugin = YtBtcMonthlyPutRatio()
    chain(env, 80_000.0, months, current_days=24)
    ctx = env.desk.option_context("BTC", env.desk.option_fee("BTC"))
    monkey = pytest.MonkeyPatch()
    monkey.setattr(mod, "is_monthly", lambda ts: True)  # whichever are listed count: the 24-day one fails the gate on its own
    try:
        assert plugin.expiry(ctx) is None and "more than 25 days" in plugin.expiry_note()
    finally:
        monkey.undo()
    chain(env, 80_000.0, months)
    ctx = env.desk.option_context("BTC", env.desk.option_fee("BTC"))
    assert plugin.expiry(ctx) == months[0]
    env.configure(max_spread_pct=100, strategies=alone())
    del env.feed.book[f"P-BTC-69000-{datetime.fromtimestamp(months[0], UTC):%d%m%y}"]
    with pytest.raises(Refused, match="no put listed at 69,000 on the current monthly"):
        env.desk.plan("BTC", NAME, months[0])


# -- the breakeven -------------------------------------------------------------------------------------


def test_the_put_side_breakeven_sits_below_leg_1_and_is_where_the_pnl_at_expiry_crosses_zero() -> None:
    now, current, nxt = 0.0, 28 * DAY, 56 * DAY
    legs = [PutLeg(70_000, -1, 5 * CV, current), PutLeg(69_000, -1, 4 * CV, current), PutLeg(82_000, 1, 1 * CV, nxt)]
    cash = 5 * CV * 1_500 + 4 * CV * 1_300 - CV * 6_000  # premium taken in on the shorts, paid on the hedge
    be = put_breakeven(legs, cash, 80_000.0, current, IV)
    assert be is not None and 55_000 < be < 70_000
    assert pnl_at(be, legs, cash, current, IV) == pytest.approx(0, abs=1e-6)
    assert pnl_at(be + 100, legs, cash, current, IV) > 0 > pnl_at(be - 100, legs, cash, current, IV)
    no_iv = put_breakeven(legs, cash, 80_000.0, current, None)  # no IV for the hedge: valued at intrinsic, which is never more
    assert no_iv is not None and no_iv >= be
    assert put_breakeven(legs, -50.0, 80_000.0, current, IV) is None  # a position that is never in profit has nothing to defend
    del now


# -- its life on the paper broker --------------------------------------------------------------------


async def test_a_fall_to_the_breakeven_rolls_leg_1_down_5000_once_and_the_exit_books_every_leg(env: Any, months: tuple[float, float]) -> None:
    await fund(env)
    chain(env, 80_000.0, months)
    d = await trader(env).decide("BTC", ["paper"])
    assert d["action"] == "open" and d["strategy"] == NAME, d["reason"]
    [st] = held()
    legs = legs_of(st.id)
    assert [(leg.side, leg.strike, leg.size) for leg in legs] == [("sell", 70_000, 5), ("sell", 69_000, 4), ("buy", 82_000, 1)]
    assert roll_state(st, legs) is State.ACTIVE_UNADJUSTED and st.exit_at == st.expiry - 3 * DAY
    assert (await trader(env).decide("BTC", ["paper"]))["action"] == "skip"  # the next tick: not entered twice

    guard = Guard(env.trading, env.settings, env.hub)
    chain(env, 77_000.0, months)  # down, but well above the breakeven
    await guard.check_structures()
    assert len(legs_of(st.id)) == 3
    be = breakeven(structure(st.id), legs_of(st.id), env.feed.quotes("BTC"), 77_000.0)
    assert be is not None and be < 70_000

    chain(env, be - 100, months)  # price falls to the breakeven
    await guard.check_structures()
    st, legs = structure(st.id), legs_of(st.id)
    assert roll_state(st, legs) is State.ACTIVE_ADJUSTED and st.adjustments == 1 and st.status == "open"
    first, rolled, hedge = legs[0], legs[-1], legs[2]
    assert first.idx == 0 and first.strike == 70_000 and first.exit_price is not None  # leg 1 bought back
    assert (rolled.idx, rolled.side, rolled.kind, rolled.strike, rolled.size, rolled.entry_price) == (3, "sell", "put", 65_000, 5, rolled.entry_price)
    assert rolled.entry_price and rolled.exit_price is None  # 5,000 below leg 1, same size, on the current expiry
    assert hedge.exit_price is None and legs[1].exit_price is None  # the hedge and leg 2 were never touched
    assert [o["purpose"] for o in reversed(env.trading.orders()) if o["purpose"] in ("adjust", "open")][-2:] == ["adjust", "open"]  # buy-back, then the new sale

    guard._adjusted.clear()
    chain(env, be - 8_000, months)  # lower still: one adjustment is all it gets
    for _ in range(3):
        await guard.check_structures()
        guard._adjusted.clear()
    assert len(legs_of(st.id)) == 4 and structure(st.id).adjustments == 1 and structure(st.id).status == "open"

    with session() as s:  # the pre-expiry exit time arrives
        row = s.get(Structure, st.id)
        row.exit_at = time.time() - 1
        s.add(row)
        s.commit()
    await guard.check_structures()
    done = env.trading.structure(st.id)
    assert done["status"] == "closed" and done["close_reason"].startswith("time exit") and all(leg["exit_price"] is not None for leg in done["legs"])
    by_leg = sum((1 if leg["side"] == "buy" else -1) * (leg["exit_price"] - leg["entry_price"]) * leg["size"] * leg["contract_value"] for leg in done["legs"])
    assert done["pnl"] == pytest.approx(by_leg - done["fees"])  # the original, the closed and the rolled legs together
    assert done["pnl"] == pytest.approx(done["entry_cash"] + done["exit_cash"] - done["fees"])
    assert [leg["idx"] for leg in done["legs"]] == [0, 1, 2, 3]
    assert (await trader(env).decide("BTC", ["paper"]))["action"] == "skip"  # one entry per monthly cycle, whatever became of it


async def test_a_roll_that_stops_half_way_is_finished_on_a_later_check_and_never_repeated_or_left_unhedged(env: Any, months: tuple[float, float]) -> None:
    await fund(env)
    rec = Recording(env.paper)
    env.brokers["paper"] = rec
    chain(env, 80_000.0, months)
    await trader(env).decide("BTC", ["paper"])
    [st] = held()
    guard = Guard(env.trading, env.settings, env.hub)
    be = breakeven(structure(st.id), legs_of(st.id), env.feed.quotes("BTC"), 80_000.0)
    assert be is not None
    rec.fail = lambda o: o.side == "sell" and not o.reduce_only  # leg 1 can be bought back; its replacement cannot be sold
    chain(env, be - 100, months)
    await guard.check_structures()
    st, legs = structure(st.id), legs_of(st.id)
    assert roll_state(st, legs) is State.ADJUSTING and st.status == "open" and "adjustment not completed" in st.error
    assert legs[0].exit_price is not None and len(legs) == 3 and legs[2].exit_price is None  # fewer shorts, hedge intact, no half-leg left behind

    await guard.check_structures()  # inside the back-off: nothing is hammered
    assert len(legs_of(st.id)) == 3

    rec.fail = None  # the exchange takes orders again, and the strategy is asked again
    guard._adjusted.clear()
    await guard.check_structures()
    st, legs = structure(st.id), legs_of(st.id)
    assert roll_state(st, legs) is State.ACTIVE_ADJUSTED and st.adjustments == 1 and st.error == ""
    assert [(leg.idx, leg.strike, leg.size) for leg in legs if leg.exit_price is None] == [(1, 69_000, 4), (2, 82_000, 1), (3, 65_000, 5)]
    guard._adjusted.clear()
    await guard.check_structures()
    assert len(legs_of(st.id)) == 4 and structure(st.id).adjustments == 1  # a finished roll is not repeated


async def test_a_leg_rejected_on_entry_unwinds_what_filled_and_a_loss_limit_is_kept_in_money(env: Any, months: tuple[float, float]) -> None:
    await fund(env)
    env.brokers["paper"] = Recording(env.paper, fail=lambda o: o.side == "sell" and not o.reduce_only)  # the hedge fills, the shorts are rejected
    chain(env, 80_000.0, months)
    await trader(env).decide("BTC", ["paper"])
    with session() as s:
        [failed] = s.exec(select(Structure)).all()
    legs = legs_of(failed.id)
    assert failed.status == "failed" and not held() and all(leg.entry_price is None or leg.exit_price is not None for leg in legs)
    assert any(leg.entry_price is not None for leg in legs)  # the hedge did fill, and was sold back: never left behind

    env.brokers["paper"] = env.paper
    env.paper.reset()
    await fund(env)  # a reset account is back to its starting balance
    await trader(env, max_loss_limit=250.0).decide("BTC", ["paper"])
    assert held()[0].loss_limit_usd == pytest.approx(250.0)


def test_cash_is_every_entry_and_every_closed_legs_exit_less_fees() -> None:
    sold = Leg(structure_id="s", idx=0, symbol="a", kind="put", strike=1.0, side="sell", size=5, contract_value=0.001, entry_price=1_000.0, entry_fee=0.1, exit_price=1_400.0, exit_fee=0.1)
    kept = Leg(structure_id="s", idx=1, symbol="b", kind="put", strike=1.0, side="buy", size=1, contract_value=0.001, entry_price=5_000.0, entry_fee=0.1)
    assert cash_of([sold, kept]) == pytest.approx(5 * 0.001 * 1_000 - 0.1 - 5 * 0.001 * 1_400 - 0.1 - 1 * 0.001 * 5_000 - 0.1)  # a rolled leg's loss is in it
    assert cash_of([Leg(structure_id="s", idx=2, symbol="c", kind="put", strike=1.0, side="sell", size=1, contract_value=0.001)]) == 0  # never filled: no cash
