"""Walking bid (and its mirror, the walking offer): the tape is red bar after bar — market sellers hit
it — yet every close and every low is higher: a big limit buyer keeps moving his bid up under them. The
sellers' own stops sit above the highs, so when a bar closes over the highest high of the walk, on buying
delta, those stops become the market buys that carry it. Taken on that close, the stop under the last dip."""

from __future__ import annotations

import itertools
from typing import Any

from app.strategies._auction import AuctionParams, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, bracket, next_level, none

WALK_BARS = 4  # bars of price climbing against the tape before the break
LEAN = 0.10  # least |delta| / volume across the walk: sellers must really have been hitting


def _walk(tape: list[dict[str, Any]], side: int) -> list[dict[str, Any]] | None:
    """The last `WALK_BARS` bars before the last one if they walk the way `side` says (+1: a bid climbing
    under red delta), else None."""
    bars = tape[-WALK_BARS - 1 : -1]
    if len(bars) < WALK_BARS or any(side * b["delta"] >= 0 for b in bars):
        return None
    dip = "low" if side > 0 else "high"  # the side of the bar the buyer (seller) holds up
    if any(side * (b["close"] - a["close"]) <= 0 or side * (b[dip] - a[dip]) <= 0 for a, b in itertools.pairwise(bars)):
        return None
    volume = sum(bought + sold for b in bars for _, bought, sold in b["levels"])
    return bars if volume > 0 and abs(sum(b["delta"] for b in bars)) / volume >= LEAN else None


class WalkingBid(Strategy):
    name = "walking_bid"
    label = "Walking bid"
    summary = "Price climbs bar after bar against red delta (a limit buyer moving his bid up): buy the close over the walk's high."
    stop_rule = "under the low of the walk's last bar (over its high, for the mirror), minus 0.25 ATR"
    target_rule = "the next level the market desk sees, else 2x the risk"
    interval = "5m"
    lookback = 120
    wants_flow = True
    wants_structure = True
    Params = AuctionParams

    def decide(self, ctx: Context) -> Decision:
        flow = ctx.flow or {}
        if not flow.get("ready"):
            return none(flow.get("note") or "no tape yet")
        c, tape = ctx.candles, flow.get("footprint") or []
        if len(tape) < WALK_BARS + 1 or not c or tape[-1]["time"] != c[-1].time:
            return none("the tape's last bar is not the bar that just closed, or it is too short")
        last = tape[-1]
        for side in (1, -1):
            bars = _walk(tape, side)
            if bars is None:
                continue
            extreme = max(b["high"] for b in bars) if side > 0 else min(b["low"] for b in bars)
            if side * (last["close"] - extreme) <= 0 or side * last["delta"] <= 0:
                return none(f"a {'bid' if side > 0 else 'offer'} walking {'up' if side > 0 else 'down'} against the tape, waiting for a close "
                            f"{'over' if side > 0 else 'under'} {extreme:,.2f} on {'buying' if side > 0 else 'selling'} delta")
            stop = (bars[-1]["low"] if side > 0 else bars[-1]["high"]) - side * stop_buffer(ctx)
            level, what = next_level(ctx.structure, side, last["close"])
            target = level if level else bracket(side, last["close"], stop, 2.0)
            why = (f"{'sellers' if side > 0 else 'buyers'} hit {WALK_BARS} bars running ({sum(b['delta'] for b in bars):+,.0f} delta) while price "
                   f"{'climbed' if side > 0 else 'fell'} on every close and dip; closed {'over' if side > 0 else 'under'} {extreme:,.2f}"
                   f"{f'; target {what}' if level else ''}")
            return trade(ctx, side, stop, target, why, self.p.min_rr)
        return none("no bid or offer walking against the tape")
