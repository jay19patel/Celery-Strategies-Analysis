"""The strategy lab: each signal traded on its own at the account's exits, on the strategy's own paper
account, measured in money and in R, and the overlaps between strategies counted with which side was right."""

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
from app.trading.service import TradingService


class Market:
    """The trading service's read side, as the lab uses it: a book per symbol, a spot and the real sizing rule."""

    perp_size = TradingService.perp_size

    def __init__(self) -> None:
        self.books: dict[str, tuple[float | None, float | None, float]] = {}
        self.feed = SimpleNamespace(spot=lambda underlying: self.spot)
        self.spot: float | None = None
        self.settings = lambda: Settings(risk_per_trade_pct=2.0, paper_starting_balance=1000.0)

    def book(self, symbol: str) -> tuple[float | None, float | None, float] | None:
        return self.books.get(symbol)


def strategy(name: str, trails: bool = True, hours: float = 24.0) -> Any:
    return SimpleNamespace(name=name, trails=trails, max_hold_hours=hours)


@pytest.fixture
def lab() -> tuple[Lab, Market]:
    market = Market()
    return Lab(market, market.settings), market


def perp(lb: Lab, name: str, bar: int, entry: float = 100.0, stop: float = 99.0, target: float = 102.0, symbol: str = "BTCUSD", cost_pct: float = 0.0) -> None:
    """One contract is worth 1 (so 1% below the entry is 1 in money) and the fees are nil."""
    lb.perp(strategy(name, trails=False), symbol, symbol[:3], bar, Decision("buy", "x", entry=entry, stop=stop, target=target), cost_pct, 1.0, 0.0)


def rows() -> dict[str, LabTrade]:
    with session() as db:
        return {r.strategy: r for r in db.exec(select(LabTrade)).all()}


async def test_a_long_reaching_its_target_earns_its_reward_less_the_costs_in_r_and_money(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    perp(lb, "a", 1, cost_pct=0.1)
    m.books["BTCUSD"] = (None, None, 101.0)
    await lb.check()
    assert rows()["a"].status == "open"
    m.books["BTCUSD"] = (None, None, 102.0)
    await lb.check()
    t = rows()["a"]
    assert t.status == "closed" and t.exit_reason == "target"
    assert t.r == pytest.approx((2.0 - 0.1) / 1.0)  # 2% move less 0.1% costs, on a 1% risk
    assert Lab.stats(1000.0)["strategies"][0]["pnl"] == pytest.approx(t.r * 20.0)  # 1R = 2% of 1,000


def test_a_signal_enters_at_the_touch_now_and_not_at_a_market_already_past_its_levels(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    m.books["BTCUSD"] = (100.3, 100.5, 100.4)
    lb.perp(strategy("long"), "BTCUSD", "BTC", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.1, contract_value=1.0, fee_rate=0.0)
    lb.perp(strategy("short"), "BTCUSD", "BTC", 1, Decision("sell", "x", entry=100.0, stop=101.0, target=98.0), cost_pct=0.1, contract_value=1.0, fee_rate=0.0)
    assert rows()["long"].entry == 100.5 and rows()["short"].entry == 100.3
    m.books["BTCUSD"] = (102.1, 102.2, 102.15)
    lb.perp(strategy("late"), "BTCUSD", "BTC", 2, Decision("buy", "x", entry=100.0, stop=99.0, target=102.0), cost_pct=0.1, contract_value=1.0, fee_rate=0.0)
    assert "late" not in rows()


async def test_a_short_stopped_loses_a_bit_more_than_1r_and_a_strategy_holds_one_trade_at_a_time(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 1, Decision("sell", "x", entry=100.0, stop=101.0, target=97.0), cost_pct=0.1, contract_value=1.0, fee_rate=0.0)
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 2, Decision("sell", "x", entry=100.0, stop=101.0, target=97.0), cost_pct=0.1, contract_value=1.0, fee_rate=0.0)
    assert len(Lab.stats(1000.0)["trades"]) == 1  # the second signal while the first is open is not a second trade
    m.books["BTCUSD"] = (None, None, 101.0)
    await lb.check()
    t = rows()["a"]
    assert t.exit_reason == "stop loss" and t.r == pytest.approx(-1.1)


async def test_the_lab_trails_like_the_guard_and_respects_the_time_limit(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    lb.perp(strategy("trail"), "BTCUSD", "BTC", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=110.0), cost_pct=0.0, contract_value=1.0, fee_rate=0.0)
    lb.perp(strategy("slow", trails=False, hours=0.0), "ETHUSD", "ETH", 1, Decision("buy", "x", entry=100.0, stop=99.0, target=110.0), cost_pct=0.0, contract_value=1.0, fee_rate=0.0)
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
    lb.option(plan, assessment(-0.5, 0.5), lots=40)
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
    lb.option(plan, assessment(0.2, 0.8), lots=10, note="no room")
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


async def test_each_strategy_carries_its_equity_in_the_order_its_trades_closed_and_sizes_on_it(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    perp(lb, "a", 1)
    m.books["BTCUSD"] = (None, None, 102.0)
    await lb.check()
    m.books["BTCUSD"] = (None, None, 100.0)  # back at the entry: a signal at its target would be refused
    perp(lb, "a", 2)
    m.books["BTCUSD"] = (None, None, 99.0)
    await lb.check()
    [record] = Lab.stats(1000.0)["strategies"]
    # +2R on 20 contracts (2% of 1,000 at a 1 stop), then 2% of 1,040 buys 20 again and loses 1R
    assert [e for _, e in record["curve"]] == pytest.approx([1040.0, 1020.0])
    assert record["equity"] == pytest.approx(1020.0) and record["return_pct"] == pytest.approx(2.0)
    assert record["max_drawdown_pct"] == pytest.approx(100 * 20 / 1040, abs=0.01) and record["total_r"] == pytest.approx(1.0)


async def test_a_position_another_strategy_holds_blocks_nothing_and_each_account_is_its_own(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    perp(lb, "a", 1)
    perp(lb, "b", 1, stop=98.0, target=104.0)  # the same underlying while a holds it
    perp(lb, "a", 2)  # a holds BTC already: not twice
    assert {r.strategy: r.qty for r in rows().values()} == {"a": 20.0, "b": 10.0}  # 2% of its own 1,000: 20 at a 1 stop, 10 at a 2 stop
    m.books["BTCUSD"] = (None, None, 99.0)  # a is stopped; b's stop is 98
    await lb.check()
    done = {r["strategy"]: r for r in Lab.stats(1000.0)["strategies"]}
    assert done["a"]["equity"] == pytest.approx(980.0) and done["b"]["equity"] == pytest.approx(1000.0) and done["b"]["open"] == 1
    assert lb.account("a")[0] == pytest.approx(980.0) and lb.account("b") == pytest.approx((1000.0, 1000.0 - 10 * 100 / 10))  # b holds 100 of margin


def test_a_signal_its_account_cannot_afford_is_measured_in_r_and_costs_nothing(lab: tuple[Lab, Market]) -> None:
    lb, _ = lab
    perp(lb, "a", 1, stop=50.0, target=200.0)  # 2% of 1,000 is 20; one contract risks 50
    t = rows()["a"]
    assert t.qty == 0 and t.risk_cash == 0 and t.margin == 0 and "cannot afford" in t.note


async def test_option_lots_follow_the_strategys_own_account_and_the_margin_it_has_free(lab: tuple[Lab, Market]) -> None:
    lb, _ = lab
    plan = option_plan("long_option", [("call", 81_000.0, "buy", 500.0, 0.35)], time.time() + 86_400)
    lb.option(plan, assessment(-0.5, 0.5), lots=40)  # 2% of 1,000 is 20: 40 lots of a 0.5 worst case
    t = rows()["long_option"]
    assert t.qty == 40 and t.risk_cash == pytest.approx(20.0) and t.margin == pytest.approx(20.0)
    capped = option_plan("capped", [("call", 81_000.0, "buy", 500.0, 0.35)], time.time() + 86_400)
    lb.option(capped, assessment(-0.5, 0.5), lots=5_000)  # more than the account can hold: 1,000 / 0.5
    assert rows()["capped"].qty == 2_000
    lb.option(option_plan("other", [("call", 81_000.0, "buy", 500.0, 0.35)], time.time() + 86_400), assessment(-0.5, 0.5), lots=0)
    assert rows()["other"].qty == 0 and "cannot afford" in rows()["other"].note


def test_the_demo_trades_fill_the_lab_and_clearing_them_leaves_every_other_trade_alone(lab: tuple[Lab, Market]) -> None:
    from app import demo_lab

    lb, _ = lab
    perp(lb, "real", 1)
    added = demo_lab.seed()
    assert added > 100 and {r["strategy"] for r in Lab.stats(1000.0)["strategies"]} >= {"real", "demo_trend_breakout"}
    assert demo_lab.clear() == added
    assert [r["strategy"] for r in Lab.stats(1000.0)["strategies"]] == ["real"]


async def test_a_strategys_detail_has_every_signal_with_its_why_its_account_and_the_results_cut_three_ways(lab: tuple[Lab, Market]) -> None:
    lb, m = lab
    other = strategy("b", trails=False)
    lb.perp(other, "ETHUSD", "ETH", 1, Decision("buy", "other idea", entry=100.0, stop=99.0, target=102.0), 0.0, 1.0, 0.0)
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 1, Decision("buy", "closed over VAH on stacked buying", entry=100.0, stop=99.0, target=102.0), 0.0, 1.0, 0.0)
    m.books["BTCUSD"] = (None, None, 102.0)
    m.books["ETHUSD"] = (None, None, 100.0)
    await lb.check()  # a hits its target
    lb.perp(strategy("a", trails=False), "BTCUSD", "BTC", 2, Decision("buy", "again", entry=100.0, stop=99.0, target=105.0), 0.0, 1.0, 0.0)  # entered at the touch, 102
    m.books["BTCUSD"] = (None, None, 98.0)
    await lb.check()  # and stopped out
    d = Lab.detail("a", 1000.0, "UTC", 30)
    assert d["strategy"] == "a" and d["record"]["trades"] == 2 and {t["strategy"] for t in d["trades"]} == {"a"}  # b's signal is not here
    newest, oldest = d["trades"]
    assert oldest["reason"] == "closed over VAH on stacked buying" and oldest["exit_reason"] == "target" and oldest["qty"] == 20
    assert oldest["equity_after"] == pytest.approx(1040.0) and newest["equity_after"] == pytest.approx(d["record"]["equity"])
    assert newest["taken"] is False and "legs" in newest and "margin" in newest  # the full view
    assert [(c["coin"], c["trades"]) for c in d["coins"]] == [("BTC", 2)]
    assert sorted(e["exit"] for e in d["exits"]) == ["stop loss", "target"]
    [day] = d["daily"]
    assert day["trades"] == 2 and day["wins"] == 1 and day["pnl"] == pytest.approx(d["record"]["pnl"])
    assert Lab.detail("nobody", 1000.0, "UTC", 30)["record"] is None  # a strategy with no trades is an empty page, not an error
    assert "reason" not in Lab.stats(1000.0)["trades"][0]  # the list stays light

