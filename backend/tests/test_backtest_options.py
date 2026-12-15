"""The option strategies replayed on recorded chains: the live desk and checks, nothing seen early."""

from __future__ import annotations

import math
import random
from dataclasses import asdict
from typing import Any

import pytest

import app.backtest.options as replay_mod
from app.backtest.options import replay, report
from app.options.pricing import LegSpec, payoff
from app.settings import Settings, StrategyConfig
from app.strategies import registry
from app.trading import autotrader
from tests.conftest import load_quotes

T0 = 1_790_000_000.0


def walk(end: float, realised: float = 0.15, count: int = 3000) -> list[dict[str, Any]]:
    rng, step = random.Random(7), 900
    sigma = realised / math.sqrt(365 * 24 * 3600 / step)
    price, start, out = 80_000.0, int(end) // step * step - count * step, []
    for i in range(count):
        close = price * math.exp(rng.gauss(0, sigma))
        out.append({"time": start + i * step, "open": price, "high": max(price, close), "low": min(price, close), "close": close, "volume": 1.0})
        price = close
    return out


def snapshot(ts: float, spot: float | None = None) -> list[dict[str, Any]]:
    quotes = load_quotes(now=T0, hours=20)  # one recorded chain, expiring 20h after T0
    return [asdict(q) | {"ts": ts, "underlying_spot": spot or q.spot} for q in quotes]


async def test_a_structure_its_own_checks_pass_is_settled_on_the_recorded_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(autotrader, "MIN_SCORE", 0)  # one quiet afternoon would never clear the regime bar
    names = [n for n in registry.names("options") if registry.option(n).default_on]  # type: ignore[union-attr]
    gate = {"min_credit_width_pct": 0, "min_pop_pct": 0}
    s = Settings(max_spread_pct=100, strategies={
        n: StrategyConfig(enabled=True, params={k: v for k, v in gate.items() if k in registry.option(n).Params.model_fields})  # type: ignore[union-attr]
        for n in names
    })
    spot = snapshot(T0)[0]["underlying_spot"]
    later = snapshot(T0 + 21 * 3600, spot * 1.01)  # past the expiry: settled on its index
    trades = await replay("BTC", iter([(T0, snapshot(T0)), (T0 + 21 * 3600, later)]), walk(T0), s, names)
    assert trades, "nothing passed its checks on the captured chain"
    for t in trades:
        assert t["opened"] == T0 and t["closed"] == T0 + 21 * 3600
        assert t["reason"].startswith("settled") or t["reason"] == "take profit"
    rows = {r["strategy"]: r for r in report(trades, names)}
    assert sum(r["trades"] for r in rows.values()) == len(trades)


def test_the_replay_feed_never_hands_over_a_bar_that_had_not_closed() -> None:
    bars = walk(T0)
    feed = replay_mod.ReplayFeed("BTC", bars)
    feed.load(T0, snapshot(T0))
    served = feed.bars("BTCUSD", 10_000)
    assert served and all(b["time"] - feed.offset + 900 <= T0 for b in served)
    assert len(served) == sum(1 for b in bars if b["time"] + 900 <= T0)


def test_a_settled_trade_books_its_payoff_less_fees_in_r_of_its_worst_case() -> None:
    held = replay_mod.Held("x", T0, T0 + 3600, [
        {"symbol": "P1", "kind": "put", "strike": 100.0, "side": "sell", "price": 2.0, "contract_value": 1.0},
        {"symbol": "P2", "kind": "put", "strike": 90.0, "side": "buy", "price": 0.5, "contract_value": 1.0},
    ], worst=8.6, fees=0.1, settle=True, edge=0.05)
    pnl, why = replay_mod._exit(held, T0 + 3600, [{"underlying_spot": 95.0}])  # type: ignore[misc]
    assert pnl == pytest.approx(payoff(held.specs(), 95.0) - 0.1) and why.startswith("settled")
    assert payoff([LegSpec("put", 100.0, "sell", 1, 2.0, 1.0)], 95.0) == pytest.approx(-3.0)
    assert replay_mod._exit(held, T0 + 1800, [{"underlying_spot": 95.0}]) is None  # a credit is held to settlement
