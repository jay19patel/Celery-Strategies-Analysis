"""The directional strategies: each signal fires on the event, not on a state, and carries a stop
and target its own logic set — on the right sides of the entry, with the target tied to the risk."""

from __future__ import annotations

import math

from app.market.delta import Candle
from app.market.indicators import supertrend
from app.strategies import registry
from app.strategies.base import Context
from app.strategies.breakout_1d_long import Breakout1dLong
from app.strategies.breakout_4h_long import Breakout4hLong
from app.strategies.ema_9_15 import Ema915
from app.strategies.supertrend import SupertrendTrend
from app.strategies.trend_4h_short import MIN_BARS, Trend4hShort

MIDNIGHT = 1_700_006_400  # 00:00 UTC


def test_every_perpetual_strategy_describes_its_own_stop_and_target() -> None:
    for name in registry.names("perp"):
        info = registry.make(name).describe()
        assert info["stop_rule"] and info["target_rule"] and info["interval"] in ("5m", "15m", "4h", "1d")


# -- Supertrend -----------------------------------------------------------------------------------

ST = SupertrendTrend()


def trend_then_flip() -> list[Candle]:
    """A long climb, a pullback deep enough to flip Supertrend down, then a rally — cut at the bar
    where it flips back up, with price still above the 50 EMA."""
    prices = [1000.0 + i * 0.5 for i in range(80)]
    prices += [prices[-1] - i * 1.2 for i in range(1, 9)]
    prices += [prices[-1] + i * 1.5 for i in range(1, 25)]
    bars = [Candle(MIDNIGHT + i * 900, p, p + 0.4, p - 0.4, p, 5.0) for i, p in enumerate(prices)]
    flips = supertrend([c.high for c in bars], [c.low for c in bars], [c.close for c in bars], 10, 3.0)
    offset = len(bars) - len(flips)
    for i in range(1, len(flips)):
        if flips[i][1] == 1 and flips[i - 1][1] == -1:
            return bars[: offset + i + 1]
    raise AssertionError("the fixture never flips up")


def test_a_supertrend_flip_with_the_trend_buys_with_the_stop_on_the_line() -> None:
    bars = trend_then_flip()
    d = ST.decide(Context("BTCUSD", "BTC", "15m", bars))
    assert d.side == "buy", d.reason
    line = supertrend([c.high for c in bars], [c.low for c in bars], [c.close for c in bars], 10, 3.0)[-1][0]
    assert d.stop == round(line, 2) and (d.stop or 0) < (d.entry or 0)
    assert math.isclose((d.target or 0) - (d.entry or 0), ST.p.reward_r * ((d.entry or 0) - (d.stop or 0)), rel_tol=1e-3)


def test_no_flip_is_no_signal() -> None:
    bars = trend_then_flip()
    later = [*bars, Candle(bars[-1].time + 900, bars[-1].close + 1, bars[-1].close + 1.4, bars[-1].close + 0.6, bars[-1].close + 1, 5.0)]
    d = ST.decide(Context("BTCUSD", "BTC", "15m", later))
    assert d.side is None and "no flip" in d.reason


# -- 4h trend ----------------------------------------------------------------------------------------

FOUR_H = 14_400


def wave(drift: float, flip: int) -> list[Candle]:
    """A 4h series drifting `drift` a bar with swings on top, cut on the first bar past MIN_BARS where
    Supertrend flips to `flip`."""
    closes = [200 + drift * i + 4 * math.sin(i / 7) for i in range(1200)]
    bars = [Candle(i * FOUR_H, closes[i - 1] if i else c, max(closes[i - 1] if i else c, c) + 0.3,
                   min(closes[i - 1] if i else c, c) - 0.3, c, 1.0) for i, c in enumerate(closes)]
    st = supertrend([c.high for c in bars], [c.low for c in bars], [c.close for c in bars], 10, 3.0)
    offset = len(bars) - len(st)
    for i in range(MIN_BARS - offset, len(st)):
        if st[i][1] == flip and st[i - 1][1] != flip:
            return bars[: offset + i + 1]
    raise AssertionError("the fixture never flips")


def four_h(candles: list[Candle]) -> Context:
    return Context("BTCUSD", "BTC", "4h", candles, cost_pct=0.12)


def test_a_4h_flip_down_below_the_200_ema_sells_with_a_wide_stop_and_a_far_target() -> None:
    bars = wave(-0.08, -1)
    strategy = Trend4hShort()
    d = strategy.decide(four_h(bars))
    assert d.side == "sell", d.reason
    risk = (d.stop or 0) - (d.entry or 0)
    assert risk > 0
    assert math.isclose((d.entry or 0) - (d.target or 0), strategy.p.reward_r * risk, rel_tol=1e-3)


def test_a_flip_up_is_not_this_strategys_trade() -> None:
    d = Trend4hShort().decide(four_h(wave(0.08, 1)))
    assert d.side is None and "no flip down" in d.reason


def test_a_4h_flip_against_the_200_ema_is_refused() -> None:
    d = Trend4hShort().decide(four_h(wave(0.08, -1)))  # a dip inside an uptrend
    assert d.side is None and "200 EMA" in d.reason


def test_the_4h_trend_waits_for_a_settled_200_ema() -> None:
    d = Trend4hShort().decide(four_h(wave(-0.08, -1)[-(MIN_BARS - 1):]))
    assert d.side is None and f"needs {MIN_BARS}" in d.reason


def test_the_4h_trend_holds_for_days_and_its_params_change_its_trade() -> None:
    assert Trend4hShort().max_hold_hours >= 24 * 5
    bars = wave(-0.08, -1)
    tight, wide = Trend4hShort({"reward_r": 2.0}).decide(four_h(bars)), Trend4hShort().decide(four_h(bars))
    assert tight.side == wide.side == "sell" and (tight.target or 0) > (wide.target or 0)  # a nearer target below a short
    assert Trend4hShort({"max_hold_hours": 48}).max_hold_hours == 48


# -- 4h breakout long ----------------------------------------------------------------------------------


def test_a_4h_close_over_the_55_bar_high_above_the_200_ema_buys_with_an_atr_stop() -> None:
    closes = [200 + 0.08 * i + 4 * math.sin(i / 7) for i in range(700)] + [270.0]  # an uptrend, then a breakout
    bars = [Candle(i * FOUR_H, c, c + 0.8, c - 0.8, c, 1.0) for i, c in enumerate(closes)]
    s = Breakout4hLong()
    d = s.decide(four_h(bars))
    assert d.side == "buy", d.reason
    risk = (d.entry or 0) - (d.stop or 0)
    assert risk > 0 and math.isclose((d.target or 0) - (d.entry or 0), s.p.reward_r * risk, rel_tol=1e-3)
    inside = [*bars[:-1], Candle(700 * FOUR_H, 250.0, 250.8, 249.2, 250.0, 1.0)]
    assert s.decide(four_h(inside)).side is None  # under the channel high
    down = [Candle(i * FOUR_H, c, c + 0.8, c - 0.8, c, 1.0) for i, c in enumerate(400 - 0.3 * i for i in range(700))]
    spike = [*down, Candle(700 * FOUR_H, 300.0, 300.8, 299.2, 300.0, 1.0)]  # over the 55-bar high, under the 200 EMA
    assert "200 EMA" in s.decide(four_h(spike)).reason


# -- daily breakout long -------------------------------------------------------------------------------

DAY = 86_400


def daily(candles: list[Candle]) -> Context:
    return Context("BTCUSD", "BTC", "1d", candles, cost_pct=0.5)


def test_a_daily_close_over_the_55_day_high_above_the_50_ema_buys_and_holds_for_weeks() -> None:
    closes = [200 + 0.4 * i + 6 * math.sin(i / 5) for i in range(200)] + [300.0]  # an uptrend, then a breakout
    bars = [Candle(i * DAY, c, c + 3, c - 3, c, 1.0) for i, c in enumerate(closes)]
    s = Breakout1dLong()
    d = s.decide(daily(bars))
    assert d.side == "buy", d.reason
    risk = (d.entry or 0) - (d.stop or 0)
    assert risk > 0 and math.isclose((d.target or 0) - (d.entry or 0), s.p.reward_r * risk, rel_tol=1e-3)
    assert s.max_hold_hours >= 24 * 20 and not s.trails
    inside = [*bars[:-1], Candle(200 * DAY, 270.0, 273.0, 267.0, 270.0, 1.0)]
    assert "55-day high" in s.decide(daily(inside)).reason
    down = [Candle(i * DAY, c, c + 3, c - 3, c, 1.0) for i, c in enumerate([600 - 3 * i for i in range(150)] + [150.0] * 60)]
    spike = [*down, Candle(210 * DAY, 155.0, 156.0, 154.0, 155.0, 1.0)]  # over the 55-day high 153, under the 50 EMA 157
    assert "50 EMA" in s.decide(daily(spike)).reason
    assert "needs" in s.decide(daily(bars[-100:])).reason


# -- 9/15 EMA close cross (the owner's rule, off by default) ---------------------------------------------

EMA915 = Ema915()


def five_m(candles: list[Candle]) -> Context:
    return Context("BTCUSD", "BTC", "5m", candles)


def flat(n: int = 20) -> list[Candle]:
    return [Candle(MIDNIGHT + i * 300, 100.0, 100.0, 100.0, 100.0, 10.0) for i in range(n)]


def test_ema_9_15_is_off_until_the_owner_switches_it_on() -> None:
    assert Ema915.default_on is False


def test_ema_9_15_buys_a_close_over_ema_15_after_a_close_under_it() -> None:
    bars = [*flat(), Candle(MIDNIGHT + 6000, 99.0, 99.5, 98.8, 99.2, 10.0), Candle(MIDNIGHT + 6300, 99.2, 100.3, 99.1, 99.4, 10.0),
            Candle(MIDNIGHT + 6600, 99.4, 100.5, 99.3, 100.4, 10.0)]
    d = EMA915.decide(five_m(bars))
    assert d.side == "buy", d.reason
    assert d.stop == bars[-1].low and d.stop < (d.entry or 0) < (d.target or 0)
    assert math.isclose((d.target or 0) - (d.entry or 0), EMA915.p.reward_r * ((d.entry or 0) - d.stop), rel_tol=1e-3)


def test_ema_9_15_sells_a_close_under_ema_9_after_a_close_over_it() -> None:
    bars = [*flat(), Candle(MIDNIGHT + 6000, 101.0, 101.2, 100.8, 100.9, 10.0), Candle(MIDNIGHT + 6300, 100.9, 101.0, 100.7, 100.8, 10.0),
            Candle(MIDNIGHT + 6600, 100.8, 100.9, 99.5, 99.6, 10.0)]
    d = EMA915.decide(five_m(bars))
    assert d.side == "sell", d.reason
    assert d.stop == bars[-1].high and (d.target or 0) < (d.entry or 0) < d.stop


def test_ema_9_15_refuses_a_state_or_a_stop_on_the_wrong_side() -> None:
    above = [Candle(MIDNIGHT + i * 300, p, p + 0.1, p - 0.1, p, 10.0) for i, p in enumerate([100.0] * 30 + [101.0, 101.1])]
    assert "no 9/15 EMA close signal" in EMA915.decide(five_m(above)).reason
    bars = [*flat(), Candle(MIDNIGHT + 6000, 99.0, 99.5, 98.8, 99.2, 10.0), Candle(MIDNIGHT + 6300, 99.2, 99.5, 99.1, 99.4, 10.0),
            Candle(MIDNIGHT + 6600, 100.4, 100.5, 100.4, 100.4, 10.0)]  # its low is the close: no room for a stop
    assert "stop beyond the entry" in EMA915.decide(five_m(bars)).reason
