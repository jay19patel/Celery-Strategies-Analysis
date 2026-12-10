"""A daily close above the highest high of the last 55 days, with price above the 50-day EMA: buy a
market making new highs in an uptrend, and hold it up to a month.

Backtested in Master Backtester (`strategy_finder/swing_lab.py`) on Binance daily bars with this
engine's execution, Delta costs and funding, no trail. The variant was picked on BTC+ETH 2019-2022
only, out of 152 rules and settings tried; SOL, XRP and PAXG (gold) were never used for a choice:

    BTC+ETH         2019-22 +1.17R a trade (39)   2023-24 +0.88R (25)   2025-26 +0.53R (14)
    SOL+XRP+PAXG    2023-26 +0.52R (52)

Every neighbour (20 or 55 days, 50 or 100 EMA, 2 or 3 ATR, 2-6R) was positive in 2019-22, 2023-24
and on the unseen symbols, and every 55-day one in 2025-26 too. The short side of the same rule
lost on the unseen symbols, so this is long only. About six trades a year per symbol: far too few
to prove anything soon, so it runs on paper and `trading/edge.py` decides what size it has earned.

    SIGNAL  the daily close clears the highest high of the `channel` days before it, above the 50 EMA.
    STOP    `stop_atr` x ATR(14) under the close.
    TARGET  `reward_r` times that risk.
    HOLD    up to `max_hold_hours`, then closed at the market.
"""

from __future__ import annotations

from pydantic import Field

from app.market.indicators import atr, ema
from app.strategies.base import Context, Decision, Params, Strategy, bracket, min_stop_pct, net_rr, none

TREND_EMA = 50
MIN_BARS = 120  # the 50 EMA needs about twice its length to forget where it was seeded
MIN_STOP_PCT = 1.0
MAX_STOP_PCT = 15.0


class BreakoutParams(Params):
    channel: int = Field(55, ge=10, le=100, description="Days whose highest high the close must clear")
    stop_atr: float = Field(2.0, ge=0.5, le=6, description="Stop this many daily ATRs under the entry")
    reward_r: float = Field(4.0, ge=1, le=10, description="Target this many times the risk")
    max_hold_hours: float = Field(720.0, ge=24, le=1440, description="Closed at the market after this long")


class Breakout1dLong(Strategy):
    name = "breakout_1d_long"
    label = "Daily Breakout Long"
    summary = f"A daily close above the last 55 days' high with price above the {TREND_EMA}-day EMA, held up to a month."
    stop_rule = "stop_atr x daily ATR(14) under the entry"
    target_rule = "reward_r x the stop distance"
    interval = "1d"
    lookback = 200
    trails = False  # held for weeks: the 1R trail gives back a trend's edge
    Params = BreakoutParams

    def decide(self, ctx: Context) -> Decision:
        c = ctx.candles
        if len(c) < max(MIN_BARS, self.p.channel + 2):
            return none(f"needs {MIN_BARS} daily bars, has {len(c)}")
        highs, lows, closes = [x.high for x in c], [x.low for x in c], [x.close for x in c]
        price, ceiling = closes[-1], max(highs[-self.p.channel - 1:-1])
        if price <= ceiling:
            return none(f"no daily close above the {self.p.channel}-day high {ceiling:,.2f}")
        trend = ema(closes, TREND_EMA)[-1]
        if price <= trend:
            return none(f"broke the {self.p.channel}-day high but price is under the {TREND_EMA} EMA ({trend:,.0f})")
        risk = self.p.stop_atr * atr(highs, lows, closes, 14)[-1]
        stop_pct = 100 * risk / price
        floor = min_stop_pct(ctx.cost_pct, MIN_STOP_PCT)
        if stop_pct < floor:
            return none(f"{self.p.stop_atr:g} ATR is only {stop_pct:.2f}%, inside the {floor:.2f}% the costs need")
        if stop_pct > MAX_STOP_PCT:
            return none(f"{self.p.stop_atr:g} ATR is {stop_pct:.2f}%, more risk than {MAX_STOP_PCT:g}%")
        stop = round(price - risk, 2)  # rounded first, so the target is exactly its multiple of the risk sent
        target = bracket(1, price, stop, self.p.reward_r)
        rr = net_rr(100 * (target - price) / price, stop_pct, ctx.cost_pct)
        return Decision(
            "buy",
            f"daily close {price:,.2f} cleared the {self.p.channel}-day high {ceiling:,.2f} above the {TREND_EMA} EMA {trend:,.0f}; "
            f"stop {self.p.stop_atr:g} ATR ({stop_pct:.2f}%), target {self.p.reward_r:g}R ({rr:.1f}:1 after costs), "
            f"held up to {self.p.max_hold_hours / 24:g} days",
            entry=price, stop=stop, target=round(target, 2),
        )
