"""The perp backtest: entries on the next open, the worse exit when a bar touches both levels, gaps
filled where the market opened, and costs taken off every trade."""

from __future__ import annotations

from typing import Any

import pytest

from app.backtest.perp import monte_carlo, simulate, summary, walk_forward
from app.strategies.base import Context, Decision, Strategy


class LongOnce(Strategy):
    """Buys on the bar at `at` with a stop 1% and a target 2% from that bar's close."""

    name = label = summary = stop_rule = target_rule = "test"
    interval = "15m"
    lookback = 1

    def __init__(self, at: int = 0) -> None:
        self.at = at
        self.seen: list[int] = []

    def decide(self, ctx: Context) -> Decision:
        bar = ctx.candles[-1]
        self.seen.append(bar.time)
        if bar.time != self.at:
            return Decision(None, "no")
        return Decision("buy", "test", entry=bar.close, stop=bar.close * 0.99, target=bar.close * 1.02)


def bars(*rows: tuple[float, float, float, float]) -> list[dict[str, Any]]:
    return [{"time": i * 900, "open": o, "high": h, "low": low, "close": c, "volume": 1.0} for i, (o, h, low, c) in enumerate(rows)]


def run(strategy: Strategy, data: list[dict[str, Any]], cost: float = 0.0, funding: float = 0.0) -> list[Any]:
    return simulate(strategy, data, "BTCUSD", "BTC", cost, funding)


def test_the_entry_is_the_next_open_and_the_target_pays_after_costs() -> None:
    s = LongOnce()
    data = bars((100, 100, 100, 100), (100.5, 101, 100.2, 100.8), (100.8, 102.5, 100.6, 102))
    [t] = run(s, data, cost=0.1)
    assert t.entry == 100.5 and t.reason == "target" and t.exit == pytest.approx(102)
    assert t.pnl_pct == pytest.approx((102 - 100.5) / 100.5 * 100 - 0.1)
    assert max(s.seen) == 0  # it decided on the first bar only; nothing after the entry was shown to it


def test_a_bar_that_touches_both_levels_is_a_stop() -> None:
    [t] = run(LongOnce(), bars((100, 100, 100, 100), (100, 103, 98, 101)))
    assert t.reason == "stop" and t.exit == pytest.approx(99)


def test_a_gap_through_the_stop_fills_at_the_open() -> None:
    [t] = run(LongOnce(), bars((100, 100, 100, 100), (100, 100.5, 99.5, 100.2), (97, 97.5, 96, 97)))
    assert t.reason == "gap through the stop" and t.exit == 97


def test_funding_is_charged_for_the_time_held() -> None:
    data = bars((100, 100, 100, 100), *[(100, 100.5, 99.5, 100)] * 40, (100, 102.5, 100, 102))
    [t] = run(LongOnce(), data, funding=0.01)
    hours = 41 * 0.25
    assert t.pnl_pct == pytest.approx(2.0 - 0.01 * hours / 8)


def test_a_trade_still_open_when_the_data_ends_is_not_counted() -> None:
    assert run(LongOnce(), bars((100, 100, 100, 100), (100, 100.5, 99.5, 100))) == []


def test_the_summary_folds_and_monte_carlo() -> None:
    from app.backtest.perp import Trade

    trades = [Trade(1, k * 3600, k * 3600 + 900, 100, 101, 1.0, p, "x") for k, p in enumerate([2.0, -1.0, -1.0, 2.0, -1.0, 2.0, -1.0, -1.0])]
    s = summary(trades)
    assert s["trades"] == 8 and s["profit_factor"] == pytest.approx(6 / 5) and s["expectancy_r"] == pytest.approx(1 / 8)
    assert s["max_drawdown_pct"] == pytest.approx(2.0)
    assert sum(f["trades"] for f in walk_forward(trades, 4)) == 8
    mc = monte_carlo(trades, runs=500)
    assert mc["drawdown_p95_pct"] >= mc["drawdown_p50_pct"] > 0


def test_the_backtest_trails_the_stop_as_the_live_guard_does() -> None:
    """Up 1.5R, then back: live, the stop has trailed to +0.75R (half the best gain) and books a gain. A backtest without
    the trail books the full 1R loss, so it was testing a different strategy from the one trading."""
    data = bars((100, 100, 100, 100), (100, 100.2, 99.9, 100.1), (100.1, 101.5, 100.0, 101.4), (101.4, 101.4, 98.0, 98.5))
    [t] = run(LongOnce(), data)
    assert t.reason == "trailing stop" and t.exit == pytest.approx(100.75) and t.pnl_pct > 0


def test_a_trailed_stop_keeps_half_the_best_gain_then_follows_one_r_behind() -> None:
    from app.backtest.perp import trailed

    assert trailed(1, 100, 1, 99, 101.2) == pytest.approx(100.6)  # +1.2R: half kept, more than 1R behind (+0.2R)
    assert trailed(1, 100, 1, 99, 104) == pytest.approx(103)  # +4R: 1R behind keeps more (75%)
    assert trailed(-1, 100, 1, 101, 98.8) == pytest.approx(99.4)  # a short, mirrored
    assert trailed(1, 100, 1, 99, 100.9) == 99  # under 1R: the strategy's stop stands


def test_a_trailed_stop_counts_its_gain_from_a_break_even_that_clears_the_stops_own_slippage() -> None:
    """Up 1.05R, then back to the entry: the stop fills 0.2% past its trigger. The break-even it keeps half the gain
    beyond is entry + slippage (the 12-14/15 live trail exits booked -0.03R each when it was the entry plus fees alone)."""
    data = bars((100, 100, 100, 100), (100, 101.05, 100, 101), (101, 101, 99.9, 100))
    [t] = simulate(LongOnce(), data, "BTCUSD", "BTC", 0.0, stop_slippage_pct=0.2)
    assert t.reason == "trailing stop" and t.exit == pytest.approx((100.2 + 0.5 * (101.05 - 100.2)) * 0.998) and t.pnl_pct > 0


def test_a_stop_fills_past_its_trigger() -> None:
    [t] = simulate(LongOnce(), bars((100, 100, 100, 100), (100, 103, 98, 101)), "BTCUSD", "BTC", 0.0, stop_slippage_pct=0.1)
    assert t.reason == "stop" and t.exit == pytest.approx(99 * 0.999)


def test_the_more_rules_tried_the_less_the_best_one_is_believed() -> None:
    from app.backtest.perp import deflated_sharpe

    rs = [1.0, -0.5, 0.8, -1.0, 1.5, 0.2, -0.4, 0.9] * 8  # 64 trades, a modest edge
    alone, among_twenty, among_hundreds = deflated_sharpe(rs, 1), deflated_sharpe(rs, 20), deflated_sharpe(rs, 500)
    assert alone is not None and among_twenty is not None and among_hundreds is not None
    assert alone > among_twenty > among_hundreds
    assert deflated_sharpe([-1.0, 0.2] * 30, 1) < 0.5  # a losing record is not an edge however few were tried
    assert deflated_sharpe([1.0, 2.0], 1) is None  # too few trades to say


def test_a_grid_runs_every_combination_and_counts_the_profitable_ones() -> None:
    from app.backtest.perp import grid

    class Shifted(LongOnce):
        def __init__(self, at: int, target_pct: float) -> None:
            super().__init__(at)
            self.target_pct = target_pct

        @property
        def max_hold_hours(self) -> float:
            return 24.0

        def decide(self, ctx: Context) -> Decision:
            d = super().decide(ctx)
            return d if not d.side else Decision("buy", "t", entry=d.entry, stop=d.stop, target=(d.entry or 0) * (1 + self.target_pct / 100))

    data = bars((100, 100, 100, 100), (100, 101.5, 99.5, 101.4), (101.4, 101.6, 101.3, 101.5), (101.5, 101.6, 101.4, 101.5))
    out = grid(lambda p: Shifted(0, p["target_pct"]), {"target_pct": [1.0, 3.0]}, data, "BTC", 0.0, 0.0)
    assert out["combinations"] == 2
    # 1%: target hit (+1R); 3%: never reached, still open when the data ends, so not counted
    assert out["best"]["params"] == {"target_pct": 1.0} and out["profitable_share"] == 1.0
