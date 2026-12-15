"""The option buyer: it buys only when the option is cheap at realised volatility, with the trend."""

from __future__ import annotations

import time
from typing import Any

import pytest
from sqlmodel import select

from app.core.db import session
from app.core.models import Structure
from app.errors import Refused
from app.settings import StrategyConfig
from app.strategies.base import OptionContext
from app.strategies.expiry_hero import ExpiryHero
from app.trading.autotrader import AutoTrader
from app.trading.guard import Guard
from tests.conftest import load_quotes

METRICS = {"atm_iv": 0.40, "vol_premium": -0.08, "vol_premium_floor": -0.05, "rv_ratio": 1.0}


def ctx(direction: float, floor: float, hours: float) -> OptionContext:
    now = time.time()
    quotes = load_quotes(now, hours)
    regime = {"direction": direction, "metrics": METRICS, "label": "trending up", "gamma": None}
    return OptionContext("BTC", quotes[0].spot or 80_000.0, now, quotes, lambda e: regime,
                         {"floor": floor, "reference": floor}, lambda price: 0.0, 100.0)


def test_expiry_hero_buys_an_otm_option_only_under_its_fair_value() -> None:
    hero = ExpiryHero()
    c = ctx(0.5, 2.0, 3)  # the market moving far more than its IV: OTM calls are cheap
    plan = hero.build(c, c.quotes[0].expiry)
    assert plan is not None and plan.legs[0].side == "buy" and plan.legs[0].kind == "call"
    assert plan.legs[0].strike > c.spot and 0.08 <= abs(plan.legs[0].delta or 0) <= 0.30
    calm = ctx(0.5, 0.01, 3)  # barely moving: every OTM option is dear
    with pytest.raises(Refused, match="fair value"):
        hero.build(calm, calm.quotes[0].expiry)
    assert hero.score({"direction": 0.05})[0] == 0  # no trend, no direction to bet on


async def test_the_auto_trader_buys_a_cheap_option_and_holds_it_without_a_premium_stop(env: Any) -> None:
    env.feed.load(3)  # inside the hero's last hours before expiry
    env.configure(max_spread_pct=100, strategies={"expiry_hero": StrategyConfig(enabled=True)} | {
        n: StrategyConfig(enabled=False) for n in ("iron_condor", "iron_butterfly", "bull_put_spread", "bear_call_spread")
    })
    env.desk.read_regime = lambda u, e: {"direction": 0.7, "metrics": METRICS, "label": "trending up", "gamma": None}  # type: ignore[method-assign]
    env.desk.realised = lambda u: {"reference": 3.0, "floor": 3.0, "forecast_24h": None}  # type: ignore[method-assign]
    d = await AutoTrader(env.desk, env.trading, env.settings, env.hub).decide("BTC", ["paper"])
    assert d["action"] == "open", d["reason"]
    with session() as s:
        [st] = s.exec(select(Structure).where(Structure.strategy == "expiry_hero")).all()
    assert st.entry_cash < 0 and st.max_loss is not None and st.take_profit_pct == 100 and st.stop_loss_pct == 100
    soon = time.time()
    st.expiry = soon + 30 * 60  # inside the time exit a seller would get
    assert not (Guard(env.trading, env.settings, env.hub).exit_reason(st, [], env.settings(), soon) or "").startswith("time exit")


async def test_the_auto_trader_refuses_a_buy_when_options_are_dear(env: Any) -> None:
    env.feed.load(3)  # inside the hero's last hours before expiry
    env.configure(max_spread_pct=100, strategies={"expiry_hero": StrategyConfig(enabled=True)} | {
        n: StrategyConfig(enabled=False) for n in ("iron_condor", "iron_butterfly", "bull_put_spread", "bear_call_spread")
    })
    env.desk.read_regime = lambda u, e: {"direction": 0.7, "metrics": METRICS, "label": "trending up", "gamma": None}  # type: ignore[method-assign]
    env.desk.realised = lambda u: {"reference": 0.01, "floor": 0.01, "forecast_24h": None}  # type: ignore[method-assign]
    d = await AutoTrader(env.desk, env.trading, env.settings, env.hub).decide("BTC", ["paper"])
    assert d["action"] == "skip" and "fair value" in d["reason"]


def test_the_forecast_centres_what_a_seller_and_a_buyer_are_judged_against() -> None:
    """IV above the highest reading was right a third of the time, above the forecast x 1.1 most of the time; no buyer rule was right."""
    from app.options.regime import RV_MARGIN, references

    ref, floor = references([0.45, 0.80, 0.55], 0.60)
    assert ref == pytest.approx(0.60 * (1 + RV_MARGIN)) and floor == 0.45  # a seller on the forecast; a buyer still on the lowest
    assert references([0.70, 0.80], 0.60)[1] == pytest.approx(0.60 * (1 - RV_MARGIN))  # or the forecast below it, never looser
    assert references([0.45, 0.80], None) == (0.80, 0.45)  # no forecast yet: each side's least kind reading
    assert references([], None) == (None, None)


@pytest.mark.parametrize(("name", "kind", "direction"), [("bull_call_spread", "call", 0.6), ("bear_put_spread", "put", -0.6)])
def test_a_debit_spread_buys_near_the_money_and_sells_further_out_with_the_trend(name: str, kind: str, direction: float) -> None:
    from app.strategies import registry

    spread = registry.make(name)
    c = ctx(direction, 2.0, 24)
    plan = spread.build(c, c.quotes[0].expiry)  # type: ignore[union-attr]
    assert plan is not None and [(leg.side, leg.kind) for leg in plan.legs] == [("buy", kind), ("sell", kind)]
    bought, sold = plan.legs
    assert (sold.strike > bought.strike) if kind == "call" else (sold.strike < bought.strike)
    cheap = {"direction": direction, "metrics": METRICS}
    assert spread.score(cheap)[0] >= 60  # with the trend and options cheap
    assert spread.score(cheap | {"direction": -direction})[0] < 60  # against it


async def test_the_auto_trader_buys_a_debit_spread_with_the_trend_when_options_are_cheap(env: Any) -> None:
    env.feed.load(24)
    env.configure(max_spread_pct=100, strategies={"bull_call_spread": StrategyConfig(enabled=True)} | {
        n: StrategyConfig(enabled=False) for n in ("iron_condor", "iron_butterfly", "bull_put_spread", "bear_call_spread", "expiry_hero", "bear_put_spread")
    })
    env.desk.read_regime = lambda u, e: {"direction": 0.7, "metrics": METRICS, "label": "trending up", "gamma": None}  # type: ignore[method-assign]
    env.desk.realised = lambda u: {"reference": 3.0, "floor": 3.0, "forecast_24h": None}  # type: ignore[method-assign]
    d = await AutoTrader(env.desk, env.trading, env.settings, env.hub).decide("BTC", ["paper"])
    assert d["action"] == "open", d["reason"]
    with session() as s:
        [st] = s.exec(select(Structure).where(Structure.strategy == "bull_call_spread")).all()
    assert st.entry_cash < 0 and st.max_loss is not None and st.max_loss <= -st.entry_cash + st.fees + 1e-9  # the debit is the worst case


def test_a_strategy_that_searches_may_trade_every_expiry_in_its_window_and_one_that_does_not_its_one() -> None:
    from dataclasses import replace

    from app.strategies import registry

    now = time.time()
    quotes = [replace(q, expiry=now + h * 3600) for h in (6, 24, 96, 200) for q in load_quotes(now, 24)]
    c = OptionContext("BTC", 80_000.0, now, quotes, lambda e: {}, {"floor": 0.5, "reference": 0.5}, lambda price: 0.0, 100.0)
    assert registry.make("iron_condor").expiries(c) == [now + 24 * 3600, now + 96 * 3600]  # 12h to 7 days
    assert ExpiryHero().expiries(c) == []  # no expiry 1-4h away: its own window, unsearched


async def test_the_auto_trader_searches_the_strike_distance_and_keeps_the_most_per_day(env: Any) -> None:
    from app.strategies import registry
    from app.trading.autotrader import MIN_EDGE, _edge, best_plan

    env.feed.load(24)
    env.configure(max_spread_pct=100)
    rich = {"atm_iv": 0.40, "vol_premium": 0.20, "vol_premium_floor": 0.20, "rv_ratio": 1.0}
    env.desk.read_regime = lambda u, e: {"direction": 0.0, "metrics": rich, "label": "range", "gamma": None}  # type: ignore[method-assign]
    env.desk.realised = lambda u: {"reference": 0.10, "floor": 0.10, "forecast_24h": None}  # type: ignore[method-assign]
    ctx = env.desk.option_context("BTC", await env.desk.fee_rate(env.feed.quotes("BTC")[0].symbol))
    best = await best_plan(env.desk, "iron_condor", {}, ctx)
    assert best["status"] == "candidate", best["status"]
    expiry, rates = best["expiry"], {}
    for d in (0.10, 0.14, 0.18, 0.22, 0.26, 0.30):
        a = await env.desk.assess(registry.make("iron_condor", {"short_delta": d}).build(ctx, expiry), 1)  # type: ignore[arg-type]
        if all(c["ok"] for c in a["checks"] if c["required"]) and _edge(a) >= MIN_EDGE:
            rates[d] = _edge(a)
    assert len(rates) > 1 and _edge(best["assessment"]) == pytest.approx(max(rates.values()))  # one expiry: the most edge wins
    assert "the best of 6" in best["reasons"][-1]
