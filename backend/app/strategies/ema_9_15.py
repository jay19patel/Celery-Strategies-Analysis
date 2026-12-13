"""9/15 EMA close signals on the 5m chart (restored at the owner's request).

    SELL  the previous close was above its EMA(9) and this close is below EMA(9).
    BUY   the previous close was below its EMA(15) and this close is above EMA(15).

Entries are evaluated only after the candle closes. The signal candle sets the stop (its low for a
buy, its high for a sell) and the target is reward_r times that risk away.

Kept at the owner's request, OFF by default: it loses on every timeframe. Backtested 2019-2026 in
Master Backtester with this engine's execution and Delta costs (5m, 15m, 1h, 4h and 1d; candle or
2 ATR stop; 2R or 3R; with and without the 200 EMA and the trail): none of 80 variants was positive
on BTC+ETH in 2025-26. This 5m rule as written: about -0.3R a trade over thousands of trades, the
same on SOL and XRP. Switch it on with its paper switch off to watch it in the lab at no cost.
"""

from __future__ import annotations

from pydantic import Field

from app.market.indicators import ema
from app.strategies.base import Context, Decision, Params, Strategy, bracket, min_stop_pct, none

FAST_EMA, SLOW_EMA = 9, 15
MIN_STOP_PCT = 0.10


class Ema915Params(Params):
    reward_r: float = Field(2.0, ge=1, le=10, description="Target this many times the risk")
    max_stop_pct: float = Field(1.5, ge=0.2, le=5, description="Refuse a signal candle taller than this % of price")


class Ema915(Strategy):
    name = "ema_9_15"
    label = "9/15 EMA Close Cross"
    summary = "Sell on a close back under EMA(9) after a close above it; buy on a close over EMA(15) after a close below it."
    stop_rule = "beyond the signal candle"
    target_rule = "reward_r x the stop distance"
    interval = "5m"
    lookback = 200
    default_on = False  # every backtested variant loses: see the docstring
    Params = Ema915Params

    def decide(self, ctx: Context) -> Decision:
        candles = ctx.candles
        if len(candles) < SLOW_EMA + 1:
            return none(f"needs {SLOW_EMA + 1} bars, has {len(candles)}")
        closes = [c.close for c in candles]
        fast, slow = ema(closes, FAST_EMA), ema(closes, SLOW_EMA)
        price, before = closes[-1], closes[-2]
        buy = before < slow[-2] and price > slow[-1]
        sell = before > fast[-2] and price < fast[-1]
        if buy == sell:  # neither, or a bar that does both: no clean signal
            return none("no 9/15 EMA close signal on this bar")

        side = 1 if buy else -1
        stop = candles[-1].low if buy else candles[-1].high
        if (stop - price) * side >= 0:
            return none("signal candle does not put the stop beyond the entry")
        stop_pct = 100 * abs(price - stop) / price
        floor = min_stop_pct(ctx.cost_pct, MIN_STOP_PCT)
        if stop_pct < floor:
            return none(f"signal candle stop is only {stop_pct:.2f}% away, inside the {floor:.2f}% the costs need")
        if stop_pct > self.p.max_stop_pct:
            return none(f"signal candle stop is {stop_pct:.2f}% away, wider than {self.p.max_stop_pct:g}%")

        return Decision(
            "buy" if buy else "sell",
            f"close crossed {'above EMA(15) after the previous close was below it' if buy else 'below EMA(9) after the previous close was above it'}; "
            f"stop beyond the signal candle ({stop_pct:.2f}%), target {self.p.reward_r:g}R",
            entry=price, stop=round(stop, 2), target=round(bracket(side, price, stop, self.p.reward_r), 2),
        )
