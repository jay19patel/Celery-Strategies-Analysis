"""The directional strategies: each signal fires on the event, not on a state, and carries a stop
and target its own logic set — on the right sides of the entry, with the target tied to the risk."""

from __future__ import annotations

import math

from app.market.delta import Candle
from app.market.indicators import supertrend
from app.strategies import registry
from app.strategies.base import Context
from app.strategies.breakout_4h_long import Breakout4hLong
from app.strategies.pcr_options import MIN_SHIFT, PcrOptions
from app.strategies.supertrend import SupertrendTrend
from app.strategies.trend_4h_short import MIN_BARS, Trend4hShort

MIDNIGHT = 1_700_006_400  # 00:00 UTC


def test_every_perpetual_strategy_describes_its_own_stop_and_target() -> None:
    for name in registry.names("perp"):
        info = registry.make(name).describe()
        assert info["stop_rule"] and info["target_rule"] and info["interval"] in ("5m", "15m", "4h")


# -- put/call shift -------------------------------------------------------------------------------

PCR = PcrOptions()


def pcr_rows(start: float, end: float, close_ts: float) -> list[dict]:
    """Five hours of minute readings: the ratio sits at `start`, then moves to `end` inside the bar
    closing at `close_ts` — so the 4h window crosses on that bar and not on the one before it."""
    n = 300
    return [
        {"ts": ts, "pcr_oi": start if ts <= close_ts - 900 else end}
        for ts in (close_ts - (n - i) * 60 for i in range(n))
    ]


def fifteen(prices: list[float]) -> list[Candle]:
    return [Candle(MIDNIGHT + i * 900, p, p + 30, p - 30, p, 5.0) for i, p in enumerate(prices)]


def test_a_rising_put_call_ratio_buys_with_the_stop_below_the_signal_candle() -> None:
    bars = fifteen([80_000.0 + i for i in range(40)])
    close = bars[-1].time + 900
    d = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=pcr_rows(0.60, 0.60 + MIN_SHIFT + 0.05, close)))
    assert d.side == "buy"
    assert d.stop is not None and d.stop < bars[-1].low
    assert math.isclose((d.target or 0) - (d.entry or 0), 2 * ((d.entry or 0) - d.stop), rel_tol=1e-6)


def test_a_falling_ratio_sells_and_a_small_move_is_nothing() -> None:
    bars = fifteen([80_000.0] * 40)
    close = bars[-1].time + 900
    down = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=pcr_rows(0.9, 0.6, close)))
    assert down.side == "sell" and (down.stop or 0) > bars[-1].high
    flat = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=pcr_rows(0.60, 0.65, close)))
    assert flat.side is None and "under" in flat.reason


def test_a_shift_already_past_the_threshold_a_bar_ago_is_not_news() -> None:
    """The crossing is the signal. Without this the same shift re-fires for hours and the strategy
    re-opens the idea after every stop, paying the round trip each time."""
    bars = fifteen([80_000.0 + i for i in range(41)])
    rows = pcr_rows(0.60, 0.60 + MIN_SHIFT + 0.05, bars[-2].time + 900)
    assert PCR.decide(Context("BTCUSD", "BTC", "15m", bars[:-1], options_history=rows)).side == "buy"

    # One bar on, with the ratio holding where it got to: the move is still 4h wide, but it is old.
    held = rows + [{"ts": rows[-1]["ts"] + 60 * i, "pcr_oi": rows[-1]["pcr_oi"]} for i in range(1, 16)]
    later = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=held))
    assert later.side is None and "already" in later.reason


def test_a_shift_that_crosses_the_other_way_still_fires() -> None:
    """A latch that only lets one side through would miss the turn."""
    bars = fifteen([80_000.0] * 41)
    close = bars[-1].time + 900
    # Rising through the threshold up to the previous bar, then falling back through it on this one.
    up = [{"ts": close - 900 - (300 - i) * 60, "pcr_oi": 0.60 + 0.25 * i / 299} for i in range(300)]
    down = [{"ts": close - 900 + 60 * i, "pcr_oi": 0.85 - 0.60 * i / 15} for i in range(1, 16)]
    d = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=up + down))
    assert d.side == "sell", d.reason


def test_without_enough_recorded_history_it_says_so() -> None:
    bars = fifteen([80_000.0] * 40)
    d = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=[]))
    assert d.side is None and "recorded" in d.reason
    stale = PCR.decide(Context("BTCUSD", "BTC", "15m", bars, options_history=pcr_rows(0.6, 0.9, bars[-1].time - 7200)))
    assert stale.side is None and "stale" in stale.reason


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
