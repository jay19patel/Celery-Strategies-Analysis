"""Value acceptance: price broke out of yesterday's value and the market accepted it — closes beyond
the edge for 30 minutes on rising volume — so the old edge turns into support (resistance). Taken on
the first pullback to it that the tape defends, with the stop back inside value. `flow_breakout`
chases the break itself; this waits for the retest."""

from __future__ import annotations

from app.market.delta import Candle
from app.strategies._auction import AuctionParams, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, bracket, next_level, none

HOLD_BARS = 6  # closes beyond the edge that make it accepted: 30 minutes of 5m bars
LOOK = 36  # how far back the breakout may be: 3 hours
BASE_BARS = 12  # the bars before the breakout its volume is measured against


class ValueAcceptance(Strategy):
    name = "value_acceptance"
    label = "Value acceptance pullback"
    summary = "Price held beyond yesterday's value for 30 minutes on rising volume: buy (sell) the first pullback to the edge that the tape defends."
    stop_rule = "back inside value: under the pullback's low and the edge, minus 0.25 ATR"
    target_rule = "the next level the market desk sees, else 2x the risk"
    interval = "5m"
    lookback = 120
    wants_flow = True
    wants_structure = True
    wants_bias = True
    Params = AuctionParams

    def decide(self, ctx: Context) -> Decision:
        f, b = ctx.flow or {}, ctx.bias or {}
        if not f.get("ready"):
            return none(f.get("note") or "no tape yet")
        if not b.get("ready"):
            return none(b.get("note") or "no day bias yet")
        c = ctx.candles
        if len(c) < LOOK + BASE_BARS:
            return none(f"needs {LOOK + BASE_BARS} bars, has {len(c)}")
        last, buffer = c[-1], stop_buffer(ctx)
        series = f.get("series") or []
        if not series or series[-1]["time"] != last.time:
            return none("the tape's last bar is not the bar that just closed")
        delta = float(series[-1]["delta"])
        why = "no close beyond yesterday's value that has held for 30 minutes"
        for side, name in ((1, "vah"), (-1, "val")):
            edge = (b.get("levels") or {}).get(name)
            if not isinstance(edge, int | float) or edge <= 0:
                continue
            got = self._edge(ctx, side, name, float(edge), delta, buffer)
            if isinstance(got, Decision):
                return got
            why = got or why
        return none(why)

    def _edge(self, ctx: Context, side: int, name: str, edge: float, delta: float, buffer: float) -> Decision | str:
        """One edge of value, long above it (+1) or short under it (-1): the decision, or why not ("" when
        price is not beyond it at all)."""
        c = ctx.candles
        last = c[-1]

        def beyond(x: Candle) -> bool:
            return side * (x.close - edge) > 0

        def touches(x: Candle) -> bool:
            return side * ((x.low if side > 0 else x.high) - edge) <= buffer

        run = 0  # the closes beyond the edge, up to the bar before the last
        while run < LOOK and beyond(c[-2 - run]):
            run += 1
        if run < HOLD_BARS or not beyond(last):
            return ""
        first = len(c) - 1 - run  # the breakout bar
        held = c[first:-1]
        if sum(x.volume for x in held) / len(held) < sum(x.volume for x in c[first - BASE_BARS : first]) / BASE_BARS:
            return f"{run * 5} min beyond {edge:,.2f}, but on no more volume than before it: not accepted"
        if any(touches(x) for x in held[1:]):
            return f"accepted beyond {edge:,.2f}, but its first pullback has already happened"
        if not touches(last):
            return f"accepted beyond {edge:,.2f}, waiting for the first pullback to it"
        if side * delta <= 0:
            return f"first pullback to {edge:,.2f}, but its delta {delta:+,.1f} is not {'buying' if side > 0 else 'selling'}: not defended"
        stop = (min if side > 0 else max)(last.low if side > 0 else last.high, edge) - side * buffer
        level, what = next_level(ctx.structure, side, last.close)
        target = level if level else bracket(side, last.close, stop, 2.0)
        reason = (f"accepted {'above' if side > 0 else 'below'} yesterday's {name.upper()} {edge:,.2f} for {run * 5} min on rising volume; "
                  f"the first pullback held on delta {delta:+,.1f}{f'; target {what}' if level else ''}")
        return trade(ctx, side, stop, target, reason, self.p.min_rr)
