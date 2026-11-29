"""Order block retest: the first time price comes back to a 15m order block it taps it and closes
away, and the block is one of three setups — long at a bull block (or the mirror, short):

    CHoCH + OB             the block was left by a change of character, not a continuation break
    liquidity grab + OB    the block's candle is the one that swept the equal lows (highs)
    OB + FVG               a fair value gap beside the block, both touched for the first time on this bar

A block that is none of the three is passed over."""

from __future__ import annotations

from app.strategies._auction import AuctionParams, stop_buffer, trade
from app.strategies.base import Context, Decision, Strategy, bracket, next_level, none


class OrderBlockRetest(Strategy):
    name = "order_block_retest"
    default_on = True
    label = "Order block retest"
    summary = "First tap of a 15m order block left by a CHoCH, a liquidity grab or beside an FVG: trade the bounce."
    stop_rule = "past the far side of the block, plus 0.25 ATR"
    target_rule = "the next level the market desk sees, else 2x the risk"
    interval = "15m"
    lookback = 120
    wants_structure = True
    Params = AuctionParams

    def decide(self, ctx: Context) -> Decision:
        structure = ctx.structure or {}
        zones = (structure.get("zones") or {}).get("zones") or []
        if not zones:
            return none((structure.get("zones") or {}).get("note") or "no zones yet")
        sweeps = (structure.get("liquidity") or {}).get("sweeps") or []
        bar = ctx.candles[-1]
        tapped = [z for z in zones if z["kind"] == "ob" and z["first_touch_at"] == bar.time]
        if not tapped:
            return none("no order block touched for the first time on this bar")
        for z in tapped:
            side = 1 if z["direction"] == "bull" else -1
            if not (bar.close > z["high"] if side > 0 else bar.close < z["low"]):
                continue  # tapped but did not close away from it
            setups = []
            if z.get("cause") == "choch":
                setups.append("CHoCH")
            if any(s["direction"] == ("low" if side > 0 else "high") and s["bar_time"] == z["created_at"] for s in sweeps):
                setups.append("liquidity grab")
            if any(f["kind"] == "fvg" and f["direction"] == z["direction"] and f["first_touch_at"] == bar.time for f in zones):
                setups.append("FVG")
            if not setups:
                continue
            stop = (z["low"] if side > 0 else z["high"]) - side * stop_buffer(ctx)
            entry = bar.close
            target, what = next_level(ctx.structure, side, entry)
            why = (f"{' + '.join(setups)} + {z['direction']} order block {z['low']:,.2f}-{z['high']:,.2f} tapped and held"
                   + (f"; target {what}" if target else ""))
            return trade(ctx, side, stop, target or bracket(side, entry, stop, 2.0), why, self.p.min_rr)
        return none("an order block was tapped, but not one of the three setups, or it did not hold")
