"""Discovery: regimes that never read the future, a held-out split no trade crosses, a gate that
rejects what luck or one trade made, and a supervisor that stands a strategy down."""

from __future__ import annotations

import math
import random
from typing import Any

from app.backtest.perp import Trade
from app.discovery import gate, regime, search
from app.discovery.config import DiscoveryConfig, Gate, Regimes, Space, Supervision
from app.discovery.run import discover
from app.discovery.supervisor import Stage, Supervisor
from app.discovery.telemetry import Audit

DAY = 86_400


def walk(n: int, seed: int = 1, drift: float = 0.002, vol: float = 0.03) -> list[dict[str, Any]]:
    rng, price, rows = random.Random(seed), 100.0, []
    for i in range(n):
        o = price
        price *= math.exp(rng.gauss(drift, vol))
        rows.append({"time": 1_600_000_000 // DAY * DAY + i * DAY, "open": o, "high": max(o, price) * 1.01,
                     "low": min(o, price) * 0.99, "close": price, "volume": 1.0})
    return rows


def trade(r: float, at: int = 0) -> Trade:
    return Trade(1, at, at + 1, 100.0, 100.0, 1.0, r, "test")  # a 1% stop: pnl_pct == r


def test_a_regime_label_never_reads_the_future() -> None:
    rows, cfg = walk(500), Regimes()
    whole, prefix = regime.label(rows, cfg), regime.label(rows[:300], cfg)
    assert prefix == {t: v for t, v in whole.items() if t in prefix}
    assert set(whole.values()) > {"unknown"}


def test_a_trade_is_read_in_the_last_regime_that_had_closed() -> None:
    day = 1_600_000_000 // DAY * DAY
    assert regime.at_entry({day - DAY: "trend_up", day: "range"}, day + 3600) == "trend_up"


def test_no_trade_crosses_the_cut() -> None:
    space = Space(strategy="breakout_1d_long", underlyings=["BTC"], grid={"channel": [20]})
    bars = {"BTC": walk(900)}
    cfg = DiscoveryConfig()
    first = search.make(space, {"channel": 20})
    embargo = first.max_hold_hours
    sp = search.split(bars, 0.3, embargo, first.lookback)
    ins = search.trades(space, {"channel": 20}, sp.insample, cfg.costs)
    oos = search.trades(space, {"channel": 20}, sp.oos, cfg.costs)
    assert ins and oos
    assert all(t.closed < sp.cut for t, _ in ins)
    assert all(t.opened >= sp.cut + embargo * 3600 for t, _ in oos)


def _gate(oos: list[float], is_rs: list[float] | None = None, stressed: list[float] | None = None) -> list[dict[str, Any]]:
    trades = [trade(r, i * 100) for i, r in enumerate(oos)]
    return gate.evaluate(Gate(min_oos_trades=10), is_rs=is_rs or oos, oos=trades, stressed_rs=stressed or oos, every=trades,
                         profitable_share=1.0, trials=1)


def failed(checks: list[dict[str, Any]]) -> set[str]:
    return {c["name"] for c in checks if not c["passed"]}


def test_a_steady_edge_passes_the_gate() -> None:
    rs = ([1.5, -1.0, 1.0, 2.0, -1.0] * 8)
    assert failed(_gate(rs)) == set()


def test_profit_from_one_trade_fails_the_gate() -> None:
    rs = [-0.2, 0.1] * 15 + [9.0]
    assert {"r_without_best_trades", "best_trades_share_of_profit"} <= failed(_gate(rs))


def test_an_edge_that_costs_remove_fails_the_gate() -> None:
    rs = [1.5, -1.0, 1.0, 2.0, -1.0] * 8
    assert "stress_expectancy_r" in failed(_gate(rs, stressed=[r - 0.8 for r in rs]))


def test_too_few_trades_fail_the_gate() -> None:
    assert "oos_trades" in failed(_gate([1.0, 2.0, -1.0]))


def sup(**kw: Any) -> Supervisor:
    s = Supervisor(Supervision(**kw), Audit())
    s.add("s", frozenset({"trend_up"}), backtest_drawdown_r=2.0)
    return s


def test_a_regime_it_did_not_earn_gets_no_size() -> None:
    s = sup()
    assert s.size("s", "range", "2026-01-01", 0)[0] == 0.0
    assert s.size("s", "trend_up", "2026-01-01", 0)[0] == 1.0
    assert s.size("s", "trend_up", "2026-01-01", 3)[0] == 0.0  # max_open


def test_a_loss_streak_pauses_then_retires() -> None:
    s = sup(loss_streak=3, pause_days=10, max_pauses=1)
    for i in range(3):
        s.record("s", -1.0, 1.0, f"2026-01-0{i + 1}")
    assert s.size("s", "trend_up", "2026-01-05", 0)[0] == 0.0
    assert s.size("s", "trend_up", "2026-01-20", 0)[0] == 1.0
    for i in range(3):
        s.record("s", -1.0, 1.0, f"2026-02-0{i + 1}")
    assert s.books["s"].stage is Stage.DEPRECATED


def test_the_day_stops_after_the_daily_loss() -> None:
    s = sup(daily_loss_r=2.0, loss_streak=99, min_drawdown_r=99)
    s.record("s", -1.0, 1.0, "2026-01-01")
    s.record("s", -1.0, 1.0, "2026-01-01")
    assert s.size("s", "trend_up", "2026-01-01", 0)[0] == 0.0
    assert s.size("s", "trend_up", "2026-01-02", 0)[0] == 1.0


def test_a_proven_edge_is_recommended_not_granted() -> None:
    s = sup(promote_trades=30, loss_streak=99, min_drawdown_r=99)
    for i in range(40):
        s.record("s", 2.0 if i % 4 else -1.0, 1.0, f"2026-01-{i % 28 + 1:02d}")
    assert s.books["s"].stage is Stage.PAPER_LIVE and s.books["s"].waiting is Stage.LIVE_SMALL
    live = sup(promote_trades=30, loss_streak=99, min_drawdown_r=99, live_enabled=True)
    for i in range(40):
        live.record("s", 2.0 if i % 4 else -1.0, 1.0, f"2026-01-{i % 28 + 1:02d}")
    assert live.books["s"].stage is Stage.LIVE_SMALL


def test_a_run_reports_every_step_and_is_repeatable() -> None:
    cfg = DiscoveryConfig(spaces=[Space(strategy="breakout_1d_long", underlyings=["BTC"], grid={"channel": [20, 30]})])
    load = lambda u, interval: walk(1500, drift=0.004)  # noqa: E731
    a, b = Audit(), Audit()
    rows, sup_out = discover(cfg, load, a)
    rows2, _ = discover(cfg, load, b)
    assert rows == rows2 and a.events == b.events
    assert {"generated", "run"} <= {e["event"] for e in a.events}
    assert rows[0]["stage"] in {"CANDIDATE", "VALIDATED"} and "strategies" in sup_out
