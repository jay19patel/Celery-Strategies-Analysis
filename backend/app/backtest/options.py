"""The option strategies replayed on the recorded chains (`data/chains`, `market.recorder`).

Every `STEP` seconds of recorded snapshots each option strategy does what the auto-trader does —
picks its expiry, scores the regime there, builds its structure, and the desk assesses it with the
strategy's own checks — on that snapshot and the stored bars before it, nothing later. A structure
that passes is traded as one lot priced where the plan fills, one open trade per
strategy, a defined-risk credit held to settlement, a debit taking profit at `DEBIT_TAKE_PROFIT_PCT`
on the touch, everything else settled at expiry on the recorded index. Results are in R of each
trade's worst case, fees both ways included.

The live code runs unchanged: each snapshot is shifted to look live now — every expiry and bar moved
by (now - snapshot time) — as the tests shift the captured chain.

    cd backend && ../.venv/bin/python -m app.backtest.options --underlying BTC
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import dataclasses
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app.config import get_config
from app.core.db import init_db
from app.errors import Refused
from app.market import recorder
from app.market.feed import MarketFeed, PerpQuote
from app.market.options import PERPETUALS, OptionQuote
from app.options.assess import DEBIT_TAKE_PROFIT_PCT, unit_risk
from app.options.pricing import LegSpec, net_premium, payoff
from app.settings import Settings
from app.strategies import registry
from app.strategies.base import OptionStrategy
from app.trading import edge
from app.trading.autotrader import MIN_EDGE, MIN_SCORE, _edge
from app.trading.desk import Desk

STEP = 900  # the auto-trader's cycle
BAR = 900  # the stored 15m series the desk reads
FIELDS = {f.name for f in dataclasses.fields(OptionQuote)}


class _NoRest:
    """No exchange in a replay: the desk falls back to its conservative default fee."""

    base_url = "replay"

    async def product(self, symbol: str) -> dict[str, Any]:
        raise RuntimeError("no exchange in a replay")


class ReplayFeed(MarketFeed):
    """One recorded snapshot at a time, shifted to look live now, and the bars that had closed by then."""

    def __init__(self, underlying: str, bars: list[dict[str, Any]]) -> None:
        super().__init__("http://replay", "ws://replay", [underlying], record=False)
        self.rest = _NoRest()  # type: ignore[assignment]
        self.underlying = underlying
        self._bars = bars  # oldest first, at their own times
        self._times = [b["time"] for b in bars]
        self.at = self.offset = 0.0

    def load(self, ts: float, rows: list[dict[str, Any]]) -> None:
        now = time.time()
        self.at, self.offset = ts, now - ts
        quotes = [OptionQuote(**{k: v for k, v in r.items() if k in FIELDS}) for r in rows]
        self.book = {q.symbol: replace(q, expiry=q.expiry + self.offset, at=now) for q in quotes}
        spot = float(rows[0].get("underlying_spot") or rows[0].get("spot") or 0.0)
        self.perps = {PERPETUALS[self.underlying]: PerpQuote(PERPETUALS[self.underlying], spot, spot, now)}

    def bars(self, symbol: str, limit: int = 3000, interval: str = "15m", since: float = 0.0) -> list[dict[str, Any]]:  # type: ignore[override]
        end = bisect.bisect_right(self._times, self.at - BAR)  # closed by the snapshot: nothing later
        return [b | {"time": b["time"] + self.offset} for b in self._bars[max(0, end - limit):end]]


@dataclass
class Held:
    strategy: str
    opened: float
    expiry: float  # at its own time, not shifted
    legs: list[dict[str, Any]]
    worst: float
    fees: float
    settle: bool
    edge: float
    exit_at: float | None = None  # at its own time, not shifted: the strategy's forced exit, before `expiry`
    take_profit_pct: float = DEBIT_TAKE_PROFIT_PCT  # 0: none

    def specs(self) -> list[LegSpec]:
        return [LegSpec(x["kind"], x["strike"], x["side"], x.get("ratio", 1), x["price"], x["contract_value"]) for x in self.legs]


def snapshots(directory: Path, underlying: str) -> Iterator[tuple[float, list[dict[str, Any]]]]:
    """Every recorded snapshot of `underlying`, oldest first, one day file in memory at a time."""
    for path in sorted((directory / underlying).glob("*.jsonl.gz")):
        rows: list[dict[str, Any]] = []
        for row in recorder.read(path):
            if rows and row["ts"] != rows[0]["ts"]:
                yield rows[0]["ts"], rows
                rows = []
            rows.append(row)
        if rows:
            yield rows[0]["ts"], rows


def _exit(h: Held, ts: float, rows: list[dict[str, Any]]) -> tuple[float, str] | None:
    """(P&L, reason) when the trade leaves on this snapshot, else None."""
    timed = h.exit_at is not None and h.exit_at <= ts < h.expiry
    if ts >= h.expiry and not timed:
        spot = float(rows[0].get("underlying_spot") or rows[0].get("spot") or 0.0)
        return (payoff(h.specs(), spot) - h.fees, f"settled at {spot:,.2f}") if spot else None
    debit = -net_premium(h.specs())
    if not timed and (h.settle or debit <= 0):
        return None
    book = {r["symbol"]: r for r in rows}
    value = 0.0
    for leg in h.legs:
        touch = (book.get(leg["symbol"]) or {}).get("bid" if leg["side"] == "buy" else "ask")
        if not touch:
            return None  # no fair price on a leg: nothing is decided on it
        value += (1 if leg["side"] == "buy" else -1) * touch * leg.get("ratio", 1) * leg["contract_value"]
    pnl = value - debit - h.fees
    if timed:
        return pnl, "time exit"
    return (pnl, "take profit") if h.take_profit_pct > 0 and pnl >= debit * h.take_profit_pct / 100 else None


async def replay(
    underlying: str, chains: Iterator[tuple[float, list[dict[str, Any]]]], bars: list[dict[str, Any]],
    settings: Settings, names: list[str],
) -> list[dict[str, Any]]:
    """Every trade the option strategies `names` would have taken on the recorded `chains`."""
    feed = ReplayFeed(underlying, bars)
    desk = Desk(feed, lambda: settings)
    plugins: dict[str, OptionStrategy] = {n: registry.make(n, settings.config(n).params) for n in names}  # type: ignore[misc]
    held: dict[str, Held] = {}
    done: list[dict[str, Any]] = []
    last_step = 0.0
    for ts, rows in chains:
        for name, h in list(held.items()):
            if (out := _exit(h, ts, rows)) is not None:
                pnl, why = out
                done.append({"strategy": name, "opened": h.opened, "closed": ts, "r": pnl / h.worst if h.worst else 0.0,
                             "pnl": pnl, "reason": why, "edge": h.edge})
                del held[name]
        if ts - last_step < STEP:
            continue
        last_step = ts
        feed.load(ts, rows)
        if not feed.book:
            continue
        ctx = desk.option_context(underlying, desk.cached_fee(next(iter(feed.book))))
        for name, plugin in plugins.items():
            if name in held or plugin.adjusts:  # a replay holds its legs as entered: it cannot say what a rolled one would have made
                continue
            expiry = plugin.expiry(ctx)
            if expiry is None or plugin.score(ctx.regime(expiry))[0] < MIN_SCORE:
                continue
            try:
                plan = plugin.build(ctx, expiry)
            except Refused:
                continue
            if plan is None:
                continue
            a = await desk.assess(plan, 1)
            if any(c["required"] and not c["ok"] for c in a["checks"]):
                continue
            held[name] = Held(
                strategy=name, opened=ts, expiry=plan.expiry - feed.offset, worst=unit_risk(a),
                fees=a["analysis"]["round_trip_fees"], settle=a["analysis"]["net_premium"] > 0 and a["analysis"]["max_loss"] is not None,
                edge=_edge(a), exit_at=None if plan.exit_at is None else plan.exit_at - feed.offset,
                take_profit_pct=DEBIT_TAKE_PROFIT_PCT if plan.take_profit_pct is None else plan.take_profit_pct,
                legs=[{"symbol": x.symbol, "kind": x.kind, "strike": x.strike, "side": x.side, "price": x.price, "ratio": x.ratio,
                       "contract_value": x.contract_value} for x in plan.legs],
            )
    return done


def report(trades: list[dict[str, Any]], names: list[str]) -> list[dict[str, Any]]:
    """Per strategy: every trade, and the ones whose expected edge cleared the account's `MIN_EDGE`."""
    out = []
    for name in names:
        rs = [t["r"] for t in trades if t["strategy"] == name]
        kept = [t["r"] for t in trades if t["strategy"] == name and t["edge"] >= MIN_EDGE]
        wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
        m = edge.measure(rs)
        out.append({
            "strategy": name, "trades": len(rs), "mean_r": m["expectancy_r"], "ci_low_r": m["ci_low_r"], "ci_high_r": m["ci_high_r"],
            "win_rate": round(100 * len(wins) / len(rs), 1) if rs else None, "total_r": round(sum(rs), 3),
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "verdict": m["verdict"], "kept": len(kept), "kept_mean_r": round(sum(kept) / len(kept), 4) if kept else None,
        })
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--underlying", default="BTC", choices=sorted(PERPETUALS))
    parser.add_argument("--strategies", nargs="*", default=None, help="default: every option strategy")
    parser.add_argument("--max-spread-pct", type=float, default=None, help="default: the Settings default")
    args = parser.parse_args()
    cfg = get_config()
    init_db(cfg.db_path)
    names = args.strategies or registry.names("options")
    settings = Settings() if args.max_spread_pct is None else Settings(max_spread_pct=args.max_spread_pct)
    bars = MarketFeed.bars(PERPETUALS[args.underlying], 40_000, "15m")
    chains = snapshots(Path(cfg.db_path).parent / "chains", args.underlying)
    trades = asyncio.run(replay(args.underlying, chains, bars, settings, names))
    print(f"{'strategy':20} {'trades':>6} {'mean R':>8} {'95% range':>17} {'win%':>6} {'PF':>6} {'total R':>8}  verdict    kept (mean R)")
    for r in report(trades, names):
        rng = "" if r["ci_low_r"] is None else f"{r['ci_low_r']:+.3f}..{r['ci_high_r']:+.3f}"
        print(f"{r['strategy']:20} {r['trades']:>6} {r['mean_r'] if r['mean_r'] is not None else '-':>8} {rng:>17} "
              f"{r['win_rate'] if r['win_rate'] is not None else '-':>6} {r['profit_factor'] or '-':>6} {r['total_r']:>8}  "
              f"{r['verdict']:10} {r['kept']} ({r['kept_mean_r'] if r['kept_mean_r'] is not None else '-'})")


if __name__ == "__main__":
    main()
