"""A+ auction: an absorption or an exhaustion on the tape at a price where yesterday's value edge
(VAH or VAL) and an option open-interest wall agree. Either pattern alone is common; at a level both
the auction and the option book defend, it is the setup worth taking. Trades the pattern's side."""

from __future__ import annotations

from app.strategies._auction import NEAR_PCT, STOP_BUFFER_ATR, AuctionParams, confirmed, fresh, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, bracket, none


def _at(price: float, levels: dict, names: tuple[str, ...]) -> tuple[str, float] | None:
    for name in names:
        at = levels.get(name)
        if isinstance(at, int | float) and at > 0 and abs(price / at - 1) * 100 <= NEAR_PCT:
            return name, float(at)
    return None


class APlusAuction(Strategy):
    name = "a_plus_auction"
    version = 2  # v2: an absorption is taken on the bar after it, once that bar confirmed it
    label = "A+ value edge + OI wall"
    summary = "Absorption or exhaustion at yesterday's VAH/VAL where an option OI wall also sits: trade the pattern."
    stop_rule = f"past the pattern's extreme, plus {STOP_BUFFER_ATR:g} ATR"
    target_rule = "yesterday's point of control, else 2x the risk"
    interval = "5m"
    lookback = 120
    wants_flow = True
    wants_bias = True
    Params = AuctionParams

    def decide(self, ctx: Context) -> Decision:
        f, b = ctx.flow or {}, ctx.bias or {}
        if not f.get("ready"):
            return none(f.get("note") or "no tape yet")
        if not b.get("ready"):
            return none(b.get("note") or "no day bias yet")
        events = confirmed(ctx, "absorption") + fresh(ctx, "exhaustion")
        if not events:
            return none("no confirmed absorption or exhaustion on the last bars")
        levels = b.get("levels") or {}
        for event in reversed(events):
            edge = _at(event["price"], levels, ("vah", "val"))
            wall = _at(event["price"], levels, ("call_wall", "put_wall"))
            if edge is None or wall is None:
                continue
            side = 1 if event["side"] == "bullish" else -1
            entry = ctx.candles[-1].close
            stop = event["price"] - side * stop_buffer(ctx)
            poc = levels.get("poc")
            target = float(poc) if isinstance(poc, int | float) and (poc - entry) * side > 0 else bracket(side, entry, stop, 2.0)
            why = (f"{event['detail']} at yesterday's {edge[0].upper()} {edge[1]:,.2f} "
                   f"and the {wall[0].replace('_', ' ')} {wall[1]:,.2f}")
            return trade(ctx, side, stop, target, why, self.p.min_rr)
        return none("a pattern on the tape, but not where yesterday's value edge and an OI wall agree")
