"""Hidden buyer under red delta (the mirror: hidden seller under green): price drops into a high-volume
node, sellers hit market orders there, yet the node holds — limit buyers absorb it. Taken only on the
proof: a close above the highest price at which the red delta was heavy (`analysis.hidden`). The stop
is under the low of the selling, the target the high before the drop."""

from __future__ import annotations

from app.analysis import hidden
from app.strategies._auction import AuctionParams, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, none

DROP_BARS = 48  # the bars before the node that hold the high the drop came from (4h of 5m)


class HvnReclaim(Strategy):
    name = "hvn_reclaim"
    label = "Hidden buyer in a volume node"
    summary = "Price falls into a high-volume node, sellers hit it with market orders and it holds: buy the close above the red delta."
    stop_rule = "past the low of the selling (the high of the buying), plus 0.25 ATR"
    target_rule = "the high before the drop (the low before the rally)"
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
        if not tape or not c or tape[-1]["time"] != c[-1].time:
            return none("the tape's last bar is not the bar that just closed")
        found = hidden.read((ctx.structure or {}).get("profile"), tape)
        armed = [s for s in found if s["state"] == "armed"]
        for s in (s for s in found if s["state"] == "triggered"):
            side, (lo, hi) = (1, -1)[s["side"] == "sell"], s["zone"]
            before = [x for x in c if x.time < s["first"]][-DROP_BARS:]
            if not before or side * (before[-1].close - (hi if side > 0 else lo)) <= 0:
                continue  # price did not drop (rally) into the node: it was already there
            target = max(x.high for x in before) if side > 0 else min(x.low for x in before)
            return trade(ctx, side, s["extreme"] - side * stop_buffer(ctx), target, f"{s['detail']}; closed through it", self.p.min_rr)
        if armed:
            a = armed[0]
            return none(f"waiting: {a['detail']} — a close {'above' if a['side'] == 'buy' else 'below'} {a['line']:,.2f} takes it")
        return none("no high-volume node held under heavy delta, or price did not close through its line")
