"""The candidates of a search space and what each did. A candidate is one strategy template with
one set of params: the strategy's own file, so what is found is exactly what would trade."""

from __future__ import annotations

import bisect
import itertools
from dataclasses import dataclass
from typing import Any

from app.backtest.perp import Trade, simulate
from app.discovery.config import Costs, Space
from app.market import resample
from app.market.options import PERPETUALS
from app.strategies import registry
from app.strategies.base import Strategy

Tagged = tuple[Trade, str]  # a trade and the underlying it was on


@dataclass(frozen=True)
class Split:
    """In-sample bars end at `cut`; out-of-sample ones start `embargo` later, so no trade of one
    holds a position into the other (and the strategies' look-back warms up on bars before it)."""

    insample: dict[str, list[dict[str, Any]]]
    oos: dict[str, list[dict[str, Any]]]
    cut: int


def candidates(space: Space) -> list[dict[str, Any]]:
    names = list(space.grid)
    return [dict(zip(names, v, strict=True)) for v in itertools.product(*(space.grid[k] for k in names))]


def make(space: Space, params: dict[str, Any]) -> Strategy:
    s = registry.make(space.strategy, params)  # an out-of-bounds value raises here, before any run
    assert isinstance(s, Strategy)
    return s


def split(bars: dict[str, list[dict[str, Any]]], holdout_share: float, embargo_hours: float, lookback: int) -> Split:
    first = min(b[0]["time"] for b in bars.values())
    last = max(b[-1]["time"] for b in bars.values())
    cut = int(first + (1 - holdout_share) * (last - first))
    insample, oos = {}, {}
    for u, rows in bars.items():
        times = [b["time"] for b in rows]
        insample[u] = rows[:bisect.bisect_left(times, cut)]
        start = bisect.bisect_left(times, cut + embargo_hours * 3600)
        oos[u] = rows[max(0, start - lookback + 1):]
    return Split(insample, oos, cut)


def trades(
    space: Space, params: dict[str, Any], bars: dict[str, list[dict[str, Any]]], costs: Costs, stress: bool = False,
) -> list[Tagged]:
    """Every underlying's trades of one candidate, in time order. `stress` multiplies every cost."""
    m = costs.stress_multiple if stress else 1.0
    out: list[Tagged] = []
    for u, rows in bars.items():
        s = make(space, params)
        if len(rows) < s.lookback + 2:
            continue
        out += [(t, u) for t in simulate(s, rows, PERPETUALS[u], u, costs.cost_pct * m, costs.funding_pct * m,
                                         s.max_hold_hours, costs.stop_slippage_pct * m)]
    return sorted(out, key=lambda x: x[0].opened)


def interval_seconds(space: Space, params: dict[str, Any]) -> int:
    return resample.seconds(make(space, params).interval)
