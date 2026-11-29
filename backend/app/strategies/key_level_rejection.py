"""Key level rejection: price comes back to a price where a delta outlier, an LVN and a TPO single
print agree (`analysis.nearby.key_levels`) and is refused there — long (or the mirror, short).

Refused means the closed bar reached the level from one side and closed back on that side, with the
tape behind it: an absorption at the level, or the bar's own delta pointing away from it."""

from __future__ import annotations

from app.analysis.nearby import CONFLUENCE_ATR, key_levels
from app.strategies._auction import AuctionParams, fresh, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, bracket, next_level, none


class KeyLevelRejection(Strategy):
    name = "key_level_rejection"
    default_on = True
    label = "Key level rejection"
    summary = "Delta outlier + LVN + single print at one price: trade the rejection when price comes back to it."
    stop_rule = "past the rejection bar's extreme, plus 0.25 ATR"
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
        structure = ctx.structure or {}
        atr = structure.get("atr") or 0.0
        levels = key_levels(atr, structure.get("profile"), flow.get("profile"))
        if not levels:
            return none("no price where a delta outlier, an LVN and a single print agree")
        if len(ctx.candles) < 2:
            return none("needs 2 bars")
        bar, before = ctx.candles[-1], ctx.candles[-2].close
        tol = CONFLUENCE_ATR * atr
        last = (flow.get("series") or [{}])[-1]
        delta = last.get("delta", 0.0) if last.get("time") == bar.time else 0.0
        absorbed = fresh(ctx, "absorption")
        for level in sorted(levels, key=lambda k: abs(k["price"] - bar.close)):
            at = level["price"]
            if before > at and bar.low <= at + tol and bar.close > at:
                side = 1
            elif before < at and bar.high >= at - tol and bar.close < at:
                side = -1
            else:
                continue
            want = "bullish" if side > 0 else "bearish"
            absorption = next((e for e in absorbed if e["side"] == want and abs(e["price"] - at) <= tol), None)
            if absorption is None and delta * side <= 0:
                return none(f"price back at the key level {at:,.2f} but the tape is not behind the rejection")
            stop = (bar.low if side > 0 else bar.high) - side * stop_buffer(ctx)
            entry = bar.close
            target, what = next_level(ctx.structure, side, entry)
            why = (f"rejected at the key level {at:,.2f} (delta outlier {level['delta']:+,.2f}, LVN {level['lvn']:,.2f}, "
                   f"single print {level['single_print']:,.2f}); "
                   + (absorption["detail"] if absorption else f"bar delta {delta:+,.2f}")
                   + (f"; target {what}" if target else ""))
            return trade(ctx, side, stop, target or bracket(side, entry, stop, 2.0), why, self.p.min_rr)
        return none("price is not at a key level")
