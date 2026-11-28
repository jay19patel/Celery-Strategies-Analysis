"""The strategy lab: each signal traded on its own at the account's exits, measured in R, and the
overlaps between strategies counted with which side was right."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from sqlmodel import select

from app.core.db import session
from app.core.models import LabTrade
from app.options.strategies import Plan, PlanLeg
from app.settings import Settings
from app.strategies.base import Decision
from app.trading.lab import Lab


class Market:
    """The trading service's read side, as the lab uses it: a book per symbol and a spot."""

    def __init__(self) -> None:
        self.books: dict[str, tuple[float | None, float | None, float]] = {}
        self.feed = SimpleNamespace(spot=lambda underlying: self.spot)
        self.spot: float | None = None

    def book(self, symbol: str) -> tuple[float | None, float | None, float] | None:
        return self.books.get(symbol)


def strategy(name: str, trails: bool = True, hours: float = 24.0) -> Any:
    return SimpleNamespace(name=name, trails=trails, max_hold_hours=hours)


@pytest.fixture
def lab() -> tuple[Lab, Market]:
    market = Market()
    return Lab(market, lambda: Settings(risk_per_trade_pct=2.0, paper_starting_balance=1000.0)), market


def rows() -> dict[str, LabTrade]:
    with session() as db:
        return {r.strategy: r for r in db.exec(select(LabTrade)).all()}


async def test_a_long_reaching_its_target_earns_its_reward_less_the_costs_in_r_and_money(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.1)
    m.books["BTCUSD"] = (None, None, 101.0)
    await lb.check()
    assert rows()["a"].status == "open"
    m.books["BTCUSD"] = (None, None, 102.0)
    await lb.check()
    t = rows()["a"]
    assert t.status == "closed" and t.exit_reason == "target"
    assert t.r == pytest.approx((2.0 - 0.1) / 1.0)  # 2% move less 0.1% costs, on a 1% risk
    assert Lab.stats()["strategies"][0]["pnl"] == pytest.approx(t.r * 20.0)  # 1R = 2% of 1,000


def test_a_signal_enters_at_the_touch_now_and_not_at_a_market_already_past_its_levels(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    m.books["BTCUSD"] = (100.3, 100.5, 100.4)
    lb.perp(strategy("long"), "BTCUSD", "BTC", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.1)
    lb.perp(strategy("short"), "BTCUSD", "BTC", 1, Decision("sell", "x", entry=100.0, stop=101.0, target=98.0), cost_pct=0.1)
    assert rows()["long"].entry == 100.5 and rows()["short"].entry == 100.3
    m.books["BTCUSD"] = (102.1, 102.2, 102.15)
    lb.perp(strategy("late"), "BTCUSD", "BTC", 2, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.1)
    assert "late" not in rows()


async def test_a_short_stopped_loses_a_bit_more_than_1r_and_a_strategy_holds_one_trade_at_a_time(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 1, Decision("sell", "x", entry=100.0, stop=101.0, target=97.0), cost_pct=0.1)
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 2, Decision("sell", "x", entry=100.0, stop=101.0, target=97.0), cost_pct=0.1)
    assert len(Lab.stats()["trades"]) == 1  # the second signal while the first is open is not a second trade
    m.books["BTCUSD"] = (None, None, 101.0)
    await lb.check()
    t = rows()["a"]
    assert t.exit_reason == "stop loss" and t.r == pytest.approx(-1.1)


async def test_the_lab_trails_like_the_guard_and_respects_the_time_limit(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    lb.perp(strategy("trail"), "BTCUSD", "BTC", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=110.0), cost_pct=0.0)
    lb.perp(strategy("slow", trails=False, hours=0.0), "ETHUSD", "ETH", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=110.0), cost_pct=0.0)
    m.books["BTCUSD"] = (None, None, 103.0)  # +3R: the stop follows 1R behind
    m.books["ETHUSD"] = (None, None, 100.5)
    await lb.check()
    assert rows()["trail"].stop == pytest.approx(102.0)
    assert rows()["slow"].exit_reason == "max hold reached" and rows()["slow"].r == pytest.approx(0.5)
    m.books["BTCUSD"] = (None, None, 102.0)
    await lb.check()
    t = rows()["trail"]
    assert t.exit_reason == "trailing stop" and t.r == pytest.approx(2.0)


def option_plan(strategy_name: str, legs: list[tuple[str, float, str, float, float]], expiry: float) -> Plan:
    return Plan(strategy_name, "BTC", expiry, 80_000.0, tuple(
        PlanLeg(symbol=f"{kind[0].upper()}-BTC-{strike:.0f}", kind=kind, strike=strike, side=side, ratio=1, price=price,
                mark=price, bid=price, ask=price, iv=0.5, delta=delta, gamma=None, theta=None, vega=None, spread_pct=0.0,
                contract_value=0.001)
        for kind, strike, side, price, delta in legs
    ))


def assessment(net: float, max_loss: float | None, fees: float = 0.0) -> dict[str, Any]:
    return {"analysis": {"net_premium": net, "max_loss": max_loss, "round_trip_fees": fees}}


async def test_a_bought_option_takes_profit_when_it_has_doubled(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    plan = option_plan("long_option", [("call", 81_000.0, "buy", 500.0, 0.35)], time.time() + 86_400)
    lb.option(plan, assessment(-0.5, 0.5))
    t = rows()["long_option"]
    assert t.direction == 1 and t.worst_case == pytest.approx(0.5)
    m.books["C-BTC-81000"] = (900.0, 950.0, 920.0)  # the bid: +0.4 on a 0.5 debit, not yet doubled
    await lb.check()
    assert rows()["long_option"].status == "open"
    m.books["C-BTC-81000"] = (1_000.0, 1_050.0, 1_020.0)
    await lb.check()
    t = rows()["long_option"]
    assert t.status == "closed" and t.r == pytest.approx(1.0) and "take profit" in t.exit_reason


async def test_a_defined_risk_credit_is_held_to_settlement_and_settled_on_the_index(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    expiry = time.time() + 1
    plan = option_plan("bull_put_spread", [("put", 78_000.0, "buy", 100.0, -0.08), ("put", 79_000.0, "sell", 300.0, -0.18)], expiry)
    lb.option(plan, assessment(0.2, 0.8), note="no room")
    t = rows()["bull_put_spread"]
    assert t.settle and t.direction == 1 and t.note == "no room"  # short a put spread: long the underlying
    m.books = {"P-BTC-78000": (1.0, 1.0, 1.0), "P-BTC-79000": (5_000.0, 5_000.0, 5_000.0)}  # a bad mark changes nothing
    m.spot = 80_000.0
    await lb.check()
    assert rows()["bull_put_spread"].status == "open"
    time.sleep(1.1)
    await lb.check()
    t = rows()["bull_put_spread"]
    assert t.status == "closed" and "settled" in t.exit_reason and t.r == pytest.approx(0.2 / 0.8)


def trade(strategy_name: str, direction: int, opened: float, closed: float, r: float) -> dict[str, Any]:
    return {"strategy": strategy_name, "underlying": "BTC", "direction": direction, "opened_at": opened, "closed_at": closed, "r": r}


def test_overlaps_count_opposite_calls_and_which_side_was_right() -> None:
    from app.trading.lab import overlaps

    pairs = overlaps([
        trade("long", 1, 0, 100, 2.0), trade("short", -1, 50, 150, -1.0),  # overlap, opposite: long was right
        trade("long", 1, 200, 300, -1.0), trade("short", -1, 250, 260, 1.5),  # overlap, opposite: short was right
        trade("long", 1, 400, 500, 1.0), trade("short", 1, 450, 470, 1.0),  # overlap, same way
        trade("long", 1, 600, 700, 1.0), trade("short", -1, 700, 800, 1.0),  # back to back: no overlap
    ])
    [p] = pairs
    assert (p["a"], p["b"]) == ("long", "short")
    assert p["overlaps"] == 3 and p["opposite"] == 2 and p["same"] == 1
    assert p["a_won"] == 1 and p["b_won"] == 1 and p["a_r"] == pytest.approx(1.0) and p["b_r"] == pytest.approx(0.5)


async def test_each_strategy_carries_its_cumulative_r_in_the_order_its_trades_closed(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.0)
    m.books["BTCUSD"] = (None, None, 102.0)
    await lb.check()
    m.books["BTCUSD"] = (None, None, 100.0)  # back at the entry: a signal at its target would be refused
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 2, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.0)
    m.books["BTCUSD"] = (None, None, 99.0)
    await lb.check()
    [record] = Lab.stats()["strategies"]
    assert [r for _, r in record["curve"]] == pytest.approx([2.0, 1.0]) and record["max_drawdown_r"] == pytest.approx(1.0)
