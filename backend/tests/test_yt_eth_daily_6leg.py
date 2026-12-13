"""The ETH six-leg daily structure: its entry window and strikes, its payoff for small, medium and sharp
moves, and its life on the paper broker — entry, marks, the loss limit, and settlement at expiry."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from sqlmodel import select

from app.core.db import session
from app.core.models import Leg, Structure
from app.errors import Refused
from app.market.feed import PerpQuote
from app.market.options import OptionQuote
from app.options.gex import bs_gamma
from app.options.pricing import bs_price, intrinsic, net_premium, payoff
from app.settings import StrategyConfig
from app.strategies import registry
from app.strategies._options import State, lifecycle
from app.strategies.yt_eth_daily_6leg import DailySixLegParams, YtEthDaily6Leg, gamma_note, resolve_expiry
from app.trading.autotrader import AutoTrader
from app.trading.guard import STOP_CONFIRM_CHECKS, Guard
from app.trading.service import exit_thresholds
from tests.test_trading import Recording

NAME = "yt_eth_daily_6leg"
SPOT = 3_002.0  # the ATM strike is 3,000
IV = 0.6
CV = 0.01  # ETH per lot


def alone(**params: Any) -> dict[str, StrategyConfig]:
    return {n: StrategyConfig(enabled=n == NAME, params=params if n == NAME else {}) for n in registry.names("options")}


def eth_chain(env: Any, spot: float = SPOT, expiry: float | None = None, minutes: float = 45.0) -> float:
    """ETH daily options 10 points apart priced by Black-Scholes at `IV`, and the perpetual at `spot`. Returns the expiry."""
    now = time.time()
    expiry = now + minutes * 60 if expiry is None else expiry
    hours = max(expiry - now, 60.0) / 3600
    day = datetime.fromtimestamp(expiry, UTC).strftime("%d%m%y")
    for strike in range(2_700, 3_310, 10):
        for kind, tag in (("call", "C"), ("put", "P")):
            mark = max(bs_price(kind, spot, strike, IV, hours), 0.05)
            sym = f"{tag}-ETH-{strike}-{day}"
            d1 = (math.log(spot / strike) + 0.5 * IV * IV * hours / 8_760) / (IV * math.sqrt(hours / 8_760))
            delta = 0.5 * (1 + math.erf(d1 / math.sqrt(2))) - (0 if kind == "call" else 1)
            env.feed.book[sym] = OptionQuote(
                symbol=sym, underlying="ETH", kind=kind, strike=float(strike), expiry=expiry, mark=mark, bid=round(mark * 0.97, 4),
                ask=round(mark * 1.03, 4), bid_size=500.0, ask_size=500.0, iv=IV, delta=delta, gamma=bs_gamma(spot, strike, IV, hours),
                theta=None, vega=None, oi=100.0, oi_usd=1.0, volume=10.0, turnover_usd=1.0, spot=spot, contract_value=CV, at=now,
            )
    env.feed.perps["ETHUSD"] = PerpQuote("ETHUSD", spot, spot, now)
    base = type(env.feed).bars

    def bars(symbol: str, limit: int = 3_000, interval: str = "15m", since: float = 0.0) -> list[dict[str, Any]]:
        k = spot / 80_000 if symbol == "ETHUSD" else 1.0  # the fake series walks around 80,000: scale it to ETH
        return [b | {c: b[c] * k for c in ("open", "high", "low", "close")} for b in base(env.feed, symbol, limit, interval, since)]

    env.feed.bars = bars
    return expiry


def trader(env: Any, **params: Any) -> AutoTrader:
    env.configure(max_spread_pct=100, risk_per_trade_pct=20, strategies=alone(**params))
    return AutoTrader(env.desk, env.trading, env.settings, env.hub)


def held() -> list[Structure]:
    with session() as s:
        return list(s.exec(select(Structure).where(Structure.status == "open")).all())


def plan_of(env: Any, **params: Any) -> Any:
    env.configure(max_spread_pct=100, strategies=alone(**params))
    expiry = eth_chain(env)
    return env.desk.plan("ETH", NAME, expiry)


# -- the window and the strikes ------------------------------------------------------------------


def test_the_entry_window_is_45_minutes_before_the_daily_expiry_give_or_take_the_tolerance() -> None:
    now = 1_800_000_000.0
    assert resolve_expiry([now + 45 * 60, now + 24 * 3600 + 45 * 60], now, 35, 55) == now + 45 * 60
    assert resolve_expiry([now + 34 * 60], now, 35, 55) is None  # too late
    assert resolve_expiry([now + 56 * 60], now, 35, 55) is None  # too early
    assert resolve_expiry([now + 3 * 3600, now + 27 * 3600], now, 35, 55) is None  # the next one is a day later, not "the daily"
    assert resolve_expiry([now - 60], now, 35, 55) is None and resolve_expiry([], now, 35, 55) is None


def test_the_parameters_refuse_a_wing_inside_the_body_an_exit_inside_the_window_and_an_unknown_underlying() -> None:
    assert DailySixLegParams().entry_minutes_before_expiry == 45 and DailySixLegParams().exit_minutes_before_expiry == 0
    with pytest.raises(ValidationError, match="outer_otm_distance"):
        DailySixLegParams(inner_otm_distance=20, outer_otm_distance=10)
    with pytest.raises(ValidationError, match="exit must come after"):
        DailySixLegParams(exit_minutes_before_expiry=40)
    with pytest.raises(ValidationError, match="underlying"):
        DailySixLegParams(underlying="DOGE")


def test_it_buys_the_atm_straddle_and_sells_the_10_and_20_point_strangles_in_the_specified_order(env: Any) -> None:
    plan = plan_of(env)
    assert [(leg.side, leg.kind, leg.strike, leg.ratio) for leg in plan.legs] == [
        ("buy", "call", 3_000, 1), ("buy", "put", 3_000, 1),
        ("sell", "call", 3_010, 1), ("sell", "put", 2_990, 1),
        ("sell", "call", 3_020, 1), ("sell", "put", 2_980, 1),
    ]
    assert len({leg.expiry for leg in plan.legs}) == 1 and plan.exit_at == plan.expiry  # all on the daily; held to settlement
    assert plan.max_qty == 1 and plan.stop_loss_usd is None


def test_the_atm_strike_follows_spot_and_a_missing_strike_is_refused_with_the_contract_named(env: Any) -> None:
    env.configure(max_spread_pct=100, strategies=alone())
    expiry = eth_chain(env, spot=3_048.0)  # nearer 3,050
    assert {leg.strike for leg in env.desk.plan("ETH", NAME, expiry).legs} == {3_050, 3_060, 3_040, 3_070, 3_030}
    expiry = eth_chain(env, spot=3_298.0)  # the chain ends at 3,300: no +10 or +20 beyond it
    with pytest.raises(Refused, match="no call listed at 3,310"):
        env.desk.plan("ETH", NAME, expiry)


def test_outside_the_window_there_is_no_expiry_to_trade(env: Any) -> None:
    env.configure(max_spread_pct=100)
    plugin = YtEthDaily6Leg()
    eth_chain(env, minutes=90)
    assert plugin.expiry(env.desk.option_context("ETH", env.desk.option_fee("ETH"))) is None
    assert "minutes before the daily expiry" in plugin.expiry_note()
    expiry = eth_chain(env, minutes=45)
    assert plugin.expiry(env.desk.option_context("ETH", env.desk.option_fee("ETH"))) == expiry
    assert YtEthDaily6Leg({"underlying": "BTC"}).expiry(env.desk.option_context("ETH", env.desk.option_fee("ETH"))) is None


# -- the payoff ------------------------------------------------------------------------------------


def test_the_payoff_is_a_plateau_between_the_shorts_then_net_short_one_call_and_one_put_with_no_wing(env: Any) -> None:
    plan = plan_of(env)
    specs, k = plan.specs(1), 3_000.0
    credit = net_premium(specs)
    inside = lambda s: sum(sg * (intrinsic(kind, strike, s)) for sg, kind, strike in  # noqa: E731
                           [(1, "call", k), (1, "put", k), (-1, "call", k + 10), (-1, "put", k - 10), (-1, "call", k + 20), (-1, "put", k - 20)]) * CV
    for s in (k - 60, k - 25, k - 15, k - 5, k, k + 5, k + 15, k + 25, k + 60):  # small, medium and sharp, both ways
        assert payoff(specs, s) == pytest.approx(credit + inside(s))  # the legs' intrinsic plus what they took in
    assert inside(k + 10) == pytest.approx(inside(k + 20)) == pytest.approx(10 * CV)  # the plateau: the best of it
    assert inside(k) == 0 and inside(k - 15) == pytest.approx(inside(k + 15))  # no skew at the money
    assert inside(k + 60) == pytest.approx(-30 * CV) and inside(k - 60) == pytest.approx(-30 * CV)  # a sharp move: net short one option each side
    assert payoff(specs, k + 120) < payoff(specs, k + 60) < payoff(specs, k + 20)  # and it keeps falling: no wing to stop it


async def test_the_loss_is_unbounded_so_it_is_sized_on_a_stress_move_and_refused_on_real_money(env: Any) -> None:
    plan = plan_of(env)
    a = await env.desk.assess(plan, 1)
    assert a["analysis"]["max_loss"] is None and a["analysis"]["stress_loss"] > 0  # sized on the move, not on a stop
    assert not any(c["name"] == "risk" and c["required"] for c in a["checks"])  # a seller's checks: liquidity, POP, edge
    note = gamma_note(plan)
    assert "net gamma" in note and "nearest short strike 8 points" in note


# -- its life on the paper broker -----------------------------------------------------------------


@pytest.fixture
def gates_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lifecycle tests are about the trade, not whether this market gives it an edge: that gate has its own test."""
    monkeypatch.setattr(YtEthDaily6Leg, "required_checks", ("liquidity",))
    monkeypatch.setattr(YtEthDaily6Leg, "edge_gated", False)


async def test_the_engines_seller_gates_decide_whether_a_market_gives_it_an_edge(env: Any) -> None:
    eth_chain(env)  # a small net debit: it wins only when ETH finishes 10-20 points from ATM, which realised volatility does not give
    d = await trader(env).decide("ETH", ["paper"])
    status = {c["strategy"]: c.get("status", "") for c in d["candidates"]}[NAME]
    assert d["action"] == "skip" and "edge at realised vol" in status and not held()
    assert (await trader(env, min_pop_pct=0).decide("ETH", ["paper"]))["action"] == "skip"  # the POP floor is a knob; the edge gate stays


async def test_entry_marks_across_small_medium_and_sharp_moves_and_settlement(env: Any, gates_off: None) -> None:
    expiry = eth_chain(env)
    auto = trader(env)
    d = await auto.decide("ETH", ["paper"])
    assert d["action"] == "open" and d["strategy"] == NAME, d["reason"]
    [st] = held()
    with session() as s:
        legs = list(s.exec(select(Leg).where(Leg.structure_id == st.id).order_by(Leg.idx)).all())
    assert [(leg.side, leg.kind, leg.strike, leg.size) for leg in legs] == [
        ("buy", "call", 3_000, 1), ("buy", "put", 3_000, 1), ("sell", "call", 3_010, 1), ("sell", "put", 2_990, 1),
        ("sell", "call", 3_020, 1), ("sell", "put", 2_980, 1),
    ]
    assert all(leg.entry_price for leg in legs) and st.exit_at == st.expiry and lifecycle(st, legs) == State.ACTIVE
    again = await auto.decide("ETH", ["paper"])  # the next tick, still inside the window: nothing is entered twice
    assert len(held()) == 1 and "already traded on this expiry" in str(again["candidates"])

    guard = Guard(env.trading, env.settings, env.hub)
    marks: dict[str, float] = {}
    for name, move in (("small", 3.0), ("medium", 15.0), ("sharp", 60.0)):
        eth_chain(env, spot=SPOT + move, expiry=expiry)
        await guard.check_structures()
        marks[name] = held()[0].mark_pnl  # type: ignore[assignment]
    assert abs(marks["small"]) < abs(marks["sharp"]) and marks["sharp"] < marks["medium"] < 0.5  # it hurts more the harder ETH moves
    assert marks["sharp"] < 0  # past the outer shorts it is net short an option on that side

    # Inside the generic pre-expiry window (60 min) it is still held: its own exit time is the settlement.
    with session() as s:
        row = s.get(Structure, st.id)
        row.expiry = row.exit_at = time.time() + 10 * 60
        s.add(row)
        s.commit()
    await guard.check_structures()
    assert held()[0].status == "open"

    with session() as s:  # the daily expiry passes with ETH at 3,030: settled at intrinsic, shorts and longs alike
        row = s.get(Structure, st.id)
        row.expiry = row.exit_at = time.time() - 60
        s.add(row)
        s.commit()
    eth_chain(env, spot=3_030.0, expiry=time.time() - 60)
    await guard.check_structures()
    done = env.trading.structure(st.id)
    assert done["status"] == "closed" and done["close_reason"].startswith("settled at expiry")
    for leg in done["legs"]:
        assert leg["exit_price"] == pytest.approx(intrinsic(leg["kind"], leg["strike"], 3_030.0))
    assert done["pnl"] == pytest.approx(done["entry_cash"] + done["exit_cash"] - done["fees"])
    assert lifecycle(Structure(**{k: v for k, v in done.items() if k in Structure.model_fields}), []) == State.CLOSED


async def test_the_loss_limit_is_the_stop_in_money_and_closes_it_after_three_checks(env: Any, gates_off: None) -> None:
    expiry = eth_chain(env)
    await trader(env, max_loss_limit=0.02).decide("ETH", ["paper"])
    [st] = held()
    assert st.loss_limit_usd == pytest.approx(0.02) and exit_thresholds(st)[1] == pytest.approx(-0.02)
    eth_chain(env, spot=SPOT + 60.0, expiry=expiry)  # a sharp move
    guard = Guard(env.trading, env.settings, env.hub)
    for _ in range(STOP_CONFIRM_CHECKS):
        await guard.check_structures()
    done = env.trading.structure(st.id)
    assert done["status"] == "closed" and done["close_reason"].startswith("stop loss")
    assert lifecycle(Structure(**{k: v for k, v in done.items() if k in Structure.model_fields}), []) == State.STOPPED_OUT


async def test_once_per_expiry_even_after_it_has_closed_and_a_rejected_leg_unwinds_the_entry(env: Any, gates_off: None) -> None:
    eth_chain(env)
    auto = trader(env)
    await auto.decide("ETH", ["paper"])
    [st] = held()
    await env.trading.close(st.id, "closed from the dashboard")
    assert not held()
    again = await auto.decide("ETH", ["paper"])
    assert again["action"] == "skip" and "already traded on this expiry" in str(again["candidates"])  # a restart cannot reopen it either

    env.paper.reset()
    eth_chain(env)
    env.brokers["paper"] = Recording(env.paper, fail=lambda o: o.side == "sell" and not o.reduce_only)  # the longs fill, the shorts are rejected
    await trader(env).decide("ETH", ["paper"])
    with session() as s:
        failed = s.exec(select(Structure).where(Structure.status == "failed")).all()
        legs = list(s.exec(select(Leg).where(Leg.structure_id == failed[0].id)).all())
    assert failed and all(leg.entry_price is None or leg.exit_price is not None for leg in legs)  # nothing is left open
    assert not held()
