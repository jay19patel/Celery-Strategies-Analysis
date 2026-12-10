"""A backtest of one directional strategy on the stored perpetual bars — the same `decide()` the
runner trades, bar by bar, with nothing from the future.

    SIGNAL   `decide()` on the bars up to and including the one that just closed.
    ENTRY    the NEXT bar's open: the runner acts after a close, at whatever the market then is.
    EXIT     the strategy's own stop and target, read on each later bar's range. A bar that touches
             both is a stop (the order inside a bar is unknown, so the worse one is assumed); a bar
             that opens past the stop fills at its open. Or the open after `max_hold_hours`.
    TRAIL    the live trailing stop (`trading.service.TRAIL_*`): from 1R in profit the stop is at
             least break-even after costs and follows the best price 1R behind, in 0.25R steps. Moved only at a
             bar's close, from that bar's extreme — the guard moves it every five seconds, so this is
             the slower, more conservative version of the same rule.
    COSTS    `cost_pct` per round trip (fees both ways and the spread), `stop_slippage_pct` on every
             stop (a stop-market fills past its trigger), and `funding_pct` for every eight hours held.

Results are in % of notional per trade and in R (multiples of the planned risk). Walk-forward folds
show whether the result holds across time, and a Monte Carlo reshuffle of the trades what drawdown
the same trades could have produced in another order.

Two guards against fooling yourself, both from `--grid`:
    ROBUST   every combination of the params given is run; an edge is one most of its neighbours
             share, not one that exists at a single setting (`grid`).
    LUCK     the deflated Sharpe ratio: the chance the best combination's per-trade Sharpe beats the
             best of `trials` strategies with no edge at all. Count every rule ever tried, not only
             this grid (`--trials`): the best of twenty random rules looks like an edge.

    python -m app.backtest.perp trend_4h_short --underlying BTC
    python -m app.backtest.perp breakout_4h_long --grid '{"channel": [40, 55, 70], "stop_atr": [1.5, 2, 3]}' --trials 25
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import random
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any

from app.analysis import resample
from app.analysis.service import candles
from app.market.options import PERPETUALS
from app.strategies.base import Context, Strategy
from app.trading.service import TRAIL_DISTANCE_R, TRAIL_START_R, TRAIL_STEP_R

FUNDING_HOURS = 8.0
EULER = 0.5772156649


@dataclass(frozen=True)
class Trade:
    side: int  # +1 long, -1 short
    opened: int  # bar time of the entry
    closed: int
    entry: float
    exit: float
    risk_pct: float  # planned distance to the stop, % of entry
    pnl_pct: float  # after costs and funding
    reason: str

    @property
    def r(self) -> float:
        return self.pnl_pct / self.risk_pct if self.risk_pct > 0 else 0.0


def trailed(side: int, entry: float, risk: float, stop: float, best: float, cost_pct: float = 0.0) -> float:
    """The stop after the price has reached `best`: the live rule, never loosened."""
    if risk <= 0 or (best - entry) * side < TRAIL_START_R * risk:
        return stop
    even = entry * (1 + side * cost_pct / 100)  # break-even after the round trip
    wanted = max(best - TRAIL_DISTANCE_R * risk, even) if side > 0 else min(best + TRAIL_DISTANCE_R * risk, even)
    return wanted if (wanted - stop) * side >= TRAIL_STEP_R * risk else stop


def simulate(
    strategy: Strategy, bars: list[dict[str, Any]], symbol: str, underlying: str,
    cost_pct: float, funding_pct: float = 0.0, max_hold_hours: float = 24.0, stop_slippage_pct: float = 0.0,
) -> list[Trade]:
    """Every trade `strategy` would have taken on `bars` (its own interval, oldest first), one at a time."""
    span = resample.seconds(strategy.interval)
    max_bars = max(1, int(max_hold_hours * 3600 / span))
    trades: list[Trade] = []
    i = strategy.lookback - 1
    while i < len(bars) - 1:
        window = candles(bars[max(0, i - strategy.lookback + 1): i + 1])
        d = strategy.decide(Context(symbol, underlying, strategy.interval, window, cost_pct=cost_pct))
        if not d.side or d.stop is None or d.target is None:
            i += 1
            continue
        side = 1 if d.side == "buy" else -1
        entry_bar = i + 1
        entry = bars[entry_bar]["open"]
        if (entry - d.stop) * side <= 0 or (d.target - entry) * side <= 0:
            i += 1  # the market opened past a level: the trade as planned no longer exists
            continue
        exit_price, reason, j = None, "", entry_bar
        last = min(len(bars) - 1, entry_bar + max_bars)
        risk, stop, best = abs(entry - d.stop), d.stop, entry
        slip = 1 - side * stop_slippage_pct / 100
        while j <= last:
            bar = bars[j]
            if (bar["open"] - stop) * side <= 0 and j > entry_bar:
                exit_price, reason = bar["open"] * slip, "gap through the stop"
            elif (bar["low"] if side > 0 else bar["high"]) * side <= stop * side:
                exit_price, reason = stop * slip, "trailing stop" if stop != d.stop else "stop"
            elif (bar["high"] if side > 0 else bar["low"]) * side >= d.target * side:
                exit_price, reason = d.target, "target"
            if exit_price is not None:
                break
            best = max(best, bar["high"]) if side > 0 else min(best, bar["low"])
            if strategy.trails:
                stop = trailed(side, entry, risk, stop, best, cost_pct)
            j += 1
        if exit_price is None:
            if last + 1 >= len(bars):
                break  # still open when the data ends: not a result
            j = last + 1
            exit_price, reason = bars[j]["open"], "max hold"
        held_hours = (bars[j]["time"] - bars[entry_bar]["time"]) / 3600 + span / 3600
        pnl = side * (exit_price - entry) / entry * 100 - cost_pct - funding_pct * held_hours / FUNDING_HOURS
        trades.append(Trade(side, int(bars[entry_bar]["time"]), int(bars[j]["time"]), entry, exit_price,
                            abs(entry - d.stop) / entry * 100, round(pnl, 6), reason))
        i = j  # one position at a time: the next signal is read from the bar the last one left on
    return trades


def summary(trades: list[Trade]) -> dict[str, Any]:
    pnls = [t.pnl_pct for t in trades]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
    n = len(pnls)
    return {
        "trades": n,
        "win_rate": round(100 * len(wins) / n, 1) if n else None,
        "total_pct": round(sum(pnls), 3),
        "expectancy_pct": round(sum(pnls) / n, 4) if n else None,
        "expectancy_r": round(sum(t.r for t in trades) / n, 3) if n else None,
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "max_drawdown_pct": round(max_drawdown(pnls), 3),
    }


def max_drawdown(pnls: list[float]) -> float:
    total = peak = worst = 0.0
    for p in pnls:
        total += p
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def walk_forward(trades: list[Trade], folds: int = 4) -> list[dict[str, Any]]:
    """The trades split into `folds` consecutive stretches of time, each summarised on its own. An
    edge is one that shows in most of them, not one carried by a single stretch."""
    if not trades:
        return []
    start, end = trades[0].opened, trades[-1].opened + 1
    width = (end - start) / folds
    return [summary([t for t in trades if start + k * width <= t.opened < start + (k + 1) * width]) for k in range(folds)]


def monte_carlo(trades: list[Trade], runs: int = 2000, seed: int = 7) -> dict[str, float | None]:
    """The same trades in `runs` random orders: the drawdown the order alone could have dealt."""
    pnls = [t.pnl_pct for t in trades]
    if len(pnls) < 2:
        return {"drawdown_p50_pct": None, "drawdown_p95_pct": None}
    rng = random.Random(seed)  # noqa: S311 - a reshuffle of trades, not a secret
    dds = []
    for _ in range(runs):
        rng.shuffle(pnls)
        dds.append(max_drawdown(pnls))
    dds.sort()
    return {"drawdown_p50_pct": round(dds[runs // 2], 3), "drawdown_p95_pct": round(dds[int(runs * 0.95)], 3)}


def report(
    strategy: Strategy, bars: list[dict[str, Any]], underlying: str, cost_pct: float, funding_pct: float, max_hold_hours: float,
    stop_slippage_pct: float = 0.0,
) -> dict[str, Any]:
    trades = simulate(strategy, bars, PERPETUALS[underlying], underlying, cost_pct, funding_pct, max_hold_hours, stop_slippage_pct)
    return {
        "strategy": strategy.name, "underlying": underlying, "interval": strategy.interval, "bars": len(bars),
        "from": bars[0]["time"] if bars else None, "to": bars[-1]["time"] if bars else None,
        "costs": {"round_trip_pct": cost_pct, "funding_pct_per_8h": funding_pct, "stop_slippage_pct": stop_slippage_pct},
        "overall": summary(trades),
        "walk_forward": walk_forward(trades),
        "monte_carlo": monte_carlo(trades),
        "exits": {r: sum(t.reason == r for t in trades) for r in ("target", "stop", "trailing stop", "gap through the stop", "max hold")},
    }


def sharpe(rs: list[float]) -> float:
    """Mean over standard deviation of the per-trade R."""
    n = len(rs)
    if n < 2:
        return 0.0
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1))
    return mean / sd if sd > 0 else 0.0


def deflated_sharpe(rs: list[float], trials: int, trial_variance: float | None = None) -> float | None:
    """The probability that the per-trade Sharpe of `rs` is above the best of `trials` strategies
    with no edge (Bailey and Lopez de Prado), corrected for the trades' skew and fat tails.
    `trial_variance` is the variance of the Sharpe across the trials; unknown, the sampling
    variance of this one's is used."""
    n = len(rs)
    if n < 3 or trials < 1:
        return None
    sr = sharpe(rs)
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / n)
    skew = sum((r - mean) ** 3 for r in rs) / n / sd**3 if sd else 0.0
    kurt = sum((r - mean) ** 4 for r in rs) / n / sd**4 if sd else 3.0
    spread = max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr)
    nd = NormalDist()
    var = trial_variance if trial_variance is not None else spread / (n - 1)
    best_of_luck = 0.0 if trials == 1 else math.sqrt(max(0.0, var)) * (
        (1 - EULER) * nd.inv_cdf(1 - 1 / trials) + EULER * nd.inv_cdf(1 - 1 / (trials * math.e)))
    return round(nd.cdf((sr - best_of_luck) * math.sqrt(n - 1) / math.sqrt(spread)), 4)


def grid(
    make: Any, combos: dict[str, list[Any]], bars: list[dict[str, Any]], underlying: str, cost_pct: float, funding_pct: float,
    stop_slippage_pct: float = 0.0, trials: int = 0,
) -> dict[str, Any]:
    """Every combination of `combos` (param -> values), each simulated: how many are profitable, the
    best, and the deflated Sharpe of the best against `trials` (at least the grid's size)."""
    names = list(combos)
    rows, rs_of = [], []
    for values in itertools.product(*(combos[k] for k in names)):
        params = dict(zip(names, values, strict=True))
        strategy = make(params)
        trades = simulate(strategy, bars, PERPETUALS[underlying], underlying, cost_pct, funding_pct, strategy.max_hold_hours, stop_slippage_pct)
        rs_of.append([t.r for t in trades])
        rows.append({"params": params} | summary(trades) | {"sharpe": round(sharpe(rs_of[-1]), 4)})
    measured = [i for i, r in enumerate(rows) if r["trades"]]
    best = max(measured, key=lambda i: rows[i]["expectancy_r"], default=None)
    sharpes = [r["sharpe"] for r in rows]
    mean_sr = sum(sharpes) / len(sharpes) if sharpes else 0.0
    var = sum((x - mean_sr) ** 2 for x in sharpes) / (len(sharpes) - 1) if len(sharpes) > 1 else None
    return {
        "combinations": len(rows),
        "profitable_share": round(sum(1 for i in measured if rows[i]["expectancy_r"] > 0) / len(measured), 3) if measured else None,
        "best": None if best is None else rows[best],
        "deflated_sharpe": None if best is None else deflated_sharpe(rs_of[best], max(trials, len(rows)), var),
        "rows": rows,
    }


def stored_bars(underlying: str, interval: str) -> list[dict[str, Any]]:
    """The strategy's own bars from the database: folded from the year of 15m bars, or from the
    month of 1m bars for a timeframe below 15m."""
    from app.market.feed import MarketFeed

    symbol = PERPETUALS[underlying]
    source = "15m" if resample.seconds(interval) >= 900 else "1m"
    return resample.fold(MarketFeed.bars(symbol, 100_000, source), source, interval)


def main() -> None:
    from app.config import get_config
    from app.core.db import init_db
    from app.strategies import registry

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("strategy", choices=registry.names("perp"))
    parser.add_argument("--underlying", default="BTC", choices=sorted(PERPETUALS))
    # Delta India perpetual taker fee 0.05% each way, 18% GST on it, plus about a tick of spread.
    parser.add_argument("--cost-pct", type=float, default=0.13, help="round trip: fees both ways and the spread, %% of notional")
    parser.add_argument("--funding-pct", type=float, default=0.01, help="paid per 8h held, %% of notional")
    parser.add_argument("--stop-slippage-pct", type=float, default=0.05, help="how far past its trigger a stop fills, %% of price")
    parser.add_argument("--max-hold-hours", type=float, default=None, help="default: the strategy's own")
    parser.add_argument("--params", type=json.loads, default={}, help='the strategy\'s params as JSON, e.g. \'{"reward_r": 3}\'')
    parser.add_argument("--grid", type=json.loads, default=None, help='params to sweep, e.g. \'{"channel": [40, 55, 70]}\'')
    parser.add_argument("--trials", type=int, default=0, help="every rule ever tried, for the deflated Sharpe (default: the grid's size)")
    args = parser.parse_args()

    strategy = registry.make(args.strategy, args.params)
    assert isinstance(strategy, Strategy)
    if strategy.wants_outlook or strategy.wants_structure or strategy.wants_flow or strategy.wants_bias:
        parser.error(f"{args.strategy} reads the market desk, the tape or the day's bias, which this backtest does not replay")
    init_db(get_config().db_path)
    bars = stored_bars(args.underlying, strategy.interval)
    hold = args.max_hold_hours or strategy.max_hold_hours
    if args.grid:
        out = grid(lambda p: registry.make(args.strategy, args.params | p), args.grid, bars, args.underlying,
                   args.cost_pct, args.funding_pct, args.stop_slippage_pct, args.trials)
        print(json.dumps(out, indent=2))
        return
    print(json.dumps(report(strategy, bars, args.underlying, args.cost_pct, args.funding_pct, hold, args.stop_slippage_pct), indent=2))


if __name__ == "__main__":
    main()
