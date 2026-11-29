"""POC step pullback: the day's point of control keeps stepping up (down) — value is moving, the market is
paying higher — so a new high is not bought. It waits for price to come back to the newest POC step; if the
tape defends it there (sellers hit it and price will not go under), that is the entry, stop under the step
(`analysis.profile.poc_path`). The mirror sells the rally back to a POC that keeps stepping down."""

from __future__ import annotations

import itertools

from app.strategies._auction import AuctionParams, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, bracket, next_level, none

STEPS = 2  # upward (downward) moves of the POC through the day before it counts as stepping
MIN_STEP_ATR = 0.25  # a move smaller than this, in 15m ATRs, is the profile redrawn, not value moving
PULLED_ATR = 1.0  # price must have been this far beyond the step within the last hour: it is a pullback, not a price sitting there


class PocStep(Strategy):
    name = "poc_step"
    label = "POC step pullback"
    summary = "The day's POC keeps stepping one way: buy (sell) the pullback to the newest step when the tape defends it."
    stop_rule = "under the newest POC step and the pullback's low (over, for the mirror), minus 0.25 ATR"
    target_rule = "the next level the market desk sees, else 2x the risk"
    interval = "5m"
    lookback = 120
    wants_flow = True
    wants_structure = True
    Params = AuctionParams

    def decide(self, ctx: Context) -> Decision:
        f, structure = ctx.flow or {}, ctx.structure or {}
        if not f.get("ready"):
            return none(f.get("note") or "no tape yet")
        pocs = [p for _, p in (structure.get("profile") or {}).get("poc_path") or []]
        atr = float(structure.get("atr") or 0.0)
        if len(pocs) < STEPS + 1 or atr <= 0:
            return none("the day's POC has not developed enough to step yet")
        c = ctx.candles
        series = f.get("series") or []
        if len(c) < 13 or not series or series[-1]["time"] != c[-1].time:
            return none("the tape's last bar is not the bar that just closed")
        last, delta, buffer = c[-1], float(series[-1]["delta"]), stop_buffer(ctx)
        for side in (1, -1):
            newest = pocs[-1]
            if sum(side * (b - a) >= MIN_STEP_ATR * atr for a, b in itertools.pairwise(pocs)) < STEPS or newest != (max if side > 0 else min)(pocs):
                continue
            near = last.low if side > 0 else last.high
            if max(side * ((x.high if side > 0 else x.low) - newest) for x in c[-13:-1]) < PULLED_ATR * atr:
                return none(f"the POC is stepping {'up' if side > 0 else 'down'} to {newest:,.2f}, but price has not been out ahead of it to pull back")
            if side * (near - newest) > buffer or side * (last.close - newest) <= 0:
                return none(f"the POC is stepping {'up' if side > 0 else 'down'} to {newest:,.2f}: waiting for a pullback to it that holds")
            if side * delta <= 0:
                return none(f"pullback to the {newest:,.2f} POC step, but its delta {delta:+,.1f} is not {'buying' if side > 0 else 'selling'}: not defended")
            stop = (min if side > 0 else max)(near, newest) - side * buffer
            level, what = next_level(structure, side, last.close)
            target = level if level else bracket(side, last.close, stop, 2.0)
            why = (f"the POC stepped {'up' if side > 0 else 'down'} {STEPS}+ times today to {newest:,.2f}; the pullback to it held on delta {delta:+,.1f}"
                   f"{f'; target {what}' if level else ''}")
            return trade(ctx, side, stop, target, why, self.p.min_rr)
        return none("the day's POC is not stepping one way")
