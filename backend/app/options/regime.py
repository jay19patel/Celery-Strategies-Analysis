"""What kind of market this is, and which structure fits it.

Two measurements decide almost everything for an options seller:

  - **Volatility premium**: the ATM IV the options are priced at, against the volatility the
    underlying has actually realised (24h and 7d, from the stored 15m bars). Selling premium pays
    on average only when IV is above what is realised; buying it pays when IV is below.
  - **Direction**: whether price is trending (hourly EMA alignment, the 24h move measured in its own
    expected moves, hourly RSI). A neutral structure loses to a trend; a credit spread wants one.

Each option strategy scores itself from these (its `score()` in `app/strategies/`), from 50, moved
by named components — every point is written down, so a score can be checked rather than trusted.
The scores are heuristics over measured numbers, not fitted probabilities; the probability of profit
is the pricing module's job.
Pure: bars and a chain summary in, numbers out.
"""

from __future__ import annotations

import math
from typing import Any

from app.market.indicators import ema, fold, parkinson_vol, realised_vol, rsi

BAR_HOURS = 0.25  # the stored series is 15m
YEAR_HOURS = 365 * 24
# A seller's premium is measured against the HAR forecast of the next day's realised volatility, 10% up. Over a year of
# daily samples (BTC, ETH) the forecast had the least error and no median bias; the highest reading, the old reference,
# was 1.19x too high. On the recorded chains of 5-15 Dec (2241 cycles), IV above the highest reading was right (above
# what then came) 33-38% of the time; IV above the forecast x 1.10 was right 92% (BTC), 84% (ETH), 72% (XAUT).
# A buyer's discount stays measured against the lowest reading, and the forecast 10% down only when that is lower still:
# on the same cycles no buyer threshold was right more than a third of the time, so a buyer is never let in more easily.
RV_MARGIN = 0.10


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def references(known: list[float], forecast: float | None) -> tuple[float | None, float | None]:
    """The volatility a seller's premium is measured against (the forecast `RV_MARGIN` up), and a buyer's discount (the
    lowest reading, or the forecast `RV_MARGIN` down when lower). With no forecast yet, the highest and the lowest reading."""
    if not known:
        return None, None
    if forecast:
        return forecast * (1 + RV_MARGIN), min(min(known), forecast * (1 - RV_MARGIN))
    return max(known), min(known)


def measure(bars: list[dict[str, Any]], spot: float, summary: dict[str, Any], forecast: float | None = None) -> dict[str, Any]:
    """The numbers the scores are made of. Anything without enough history is None. `forecast` is
    the next day's realised volatility as the HAR model reads it (`indicators.har_forecast`)."""
    closes = [b["close"] for b in bars]
    rv_24h = realised_vol(closes[-97:], BAR_HOURS) if len(closes) >= 97 else None
    rv_7d = realised_vol(closes[-673:], BAR_HOURS) if len(closes) >= 200 else None
    rv_range_24h = parkinson_vol(bars[-96:], BAR_HOURS) if len(bars) >= 96 else None
    known = [v for v in (rv_24h, rv_7d, rv_range_24h, forecast) if v]
    rv_ref, rv_floor = references(known, forecast)
    iv = summary.get("atm_iv")

    change_24h = closes[-1] / closes[-97] - 1 if len(closes) >= 97 and closes[-97] else None
    z_24h = change_24h / (rv_ref * math.sqrt(24 / YEAR_HOURS)) if change_24h is not None and rv_ref else None

    hourly = fold(bars, 3600)
    h_closes = [b["close"] for b in hourly]
    ema_fast = ema(h_closes, 20)[-1] if len(h_closes) >= 50 else None
    ema_slow = ema(h_closes, 50)[-1] if len(h_closes) >= 50 else None
    last_day = bars[-96:]
    high_24h = max((b["high"] for b in last_day), default=None)
    low_24h = min((b["low"] for b in last_day), default=None)
    max_pain = summary.get("max_pain")

    return {
        "spot": spot,
        "atm_iv": iv,
        "rv_24h": rv_24h,
        "rv_7d": rv_7d,
        "rv_range_24h": rv_range_24h,
        "rv_forecast_24h": forecast,
        "vol_premium": (iv - rv_ref) if iv and rv_ref else None,
        "vol_premium_floor": (iv - rv_floor) if iv and rv_floor else None,
        "rv_ratio": (rv_24h / rv_7d) if rv_24h and rv_7d else None,
        "change_24h_pct": None if change_24h is None else 100 * change_24h,
        "z_24h": z_24h,
        "ema_fast_1h": ema_fast,
        "ema_slow_1h": ema_slow,
        "rsi_1h": (rsi(h_closes, 14) or [None])[-1],
        "range_position_24h": (spot - low_24h) / (high_24h - low_24h) if high_24h and low_24h and high_24h > low_24h else None,
        "implied_move_pct": summary.get("implied_move_pct"),
        "max_pain": max_pain,
        "max_pain_distance_pct": 100 * (max_pain - spot) / spot if max_pain and spot else None,
        "pcr_oi": summary.get("pcr_oi"),
        "skew_25d": summary.get("skew_25d"),
        "call_wall": summary.get("call_wall"),
        "put_wall": summary.get("put_wall"),
        "bars": len(bars),
    }


def direction(m: dict[str, Any]) -> tuple[float, list[str]]:
    """-1 (strong down) .. +1 (strong up), with the parts that made it."""
    parts: list[str] = []
    d = 0.0
    if m["ema_fast_1h"] and m["ema_slow_1h"]:
        up = m["ema_fast_1h"] > m["ema_slow_1h"] and m["spot"] > m["ema_fast_1h"]
        down = m["ema_fast_1h"] < m["ema_slow_1h"] and m["spot"] < m["ema_fast_1h"]
        if up or down:
            d += 0.4 if up else -0.4
            parts.append(f"hourly EMA20 {'above' if up else 'below'} EMA50 with price {'over' if up else 'under'} both")
    if m["z_24h"] is not None:
        d += _clamp(m["z_24h"] / 2, -1, 1) * 0.4
        parts.append(f"24h move {m['change_24h_pct']:+.2f}% = {m['z_24h']:+.2f} expected moves")
    if m["rsi_1h"] is not None:
        d += (m["rsi_1h"] - 50) / 50 * 0.2
        parts.append(f"hourly RSI {m['rsi_1h']:.0f}")
    return _clamp(d, -1, 1), parts


def label(m: dict[str, Any], d: float) -> str:
    if d > 0.45:
        return "trending up"
    if d < -0.45:
        return "trending down"
    if m["rv_ratio"] and m["rv_ratio"] > 1.4:
        return "volatile"
    if m["rv_ratio"] and m["rv_ratio"] < 0.75 and abs(d) < 0.25:
        return "quiet range"
    return "range"


Part = tuple[str, float]


def scored(parts: list[Part]) -> tuple[int, list[str]]:
    """A rule score from 50, moved by named components; every point that moved it is listed."""
    total = 50 + sum(p for _, p in parts)
    return round(_clamp(total, 0, 100)), [f"{text} ({points:+.0f})" for text, points in parts if abs(points) >= 0.5]


def premium(m: dict[str, Any], sell: bool, weight: float = 2.5) -> list[Part]:
    """IV against realised: a seller judged on the highest reading, a buyer on the lowest."""
    vp = m["vol_premium" if sell else "vol_premium_floor"]
    if vp is None:
        return [("no realised volatility yet to compare IV with", -10 if sell else -5)]
    vp_pts = 100 * vp
    pts = _clamp(vp_pts * weight * (1 if sell else -1), -25, 25)
    word = "premium" if vp_pts >= 0 else "discount"
    return [(f"IV {100 * m['atm_iv']:.1f}% vs realised {100 * (m['atm_iv'] - vp):.1f}%: {abs(vp_pts):.1f} vol pts {word}", pts)]


def pinned(gamma: str | None) -> list[Part]:
    """The option book's own hedging (`options.gex`): positive gamma damps moves, negative chases them."""
    return [("positive gamma: hedgers damp moves", 8)] if gamma == "positive" else [("negative gamma: hedgers chase moves", -12)] if gamma == "negative" else []


MIN_DIRECTION = 0.3  # of `direction` in a debit spread's favour
CHASE_Z = 1.5  # expected moves in 24h


def directionless(d: float, way: int) -> list[Part]:
    """A debit spread bets on direction alone: under `MIN_DIRECTION` of it pointing `way` (+1 up, -1 down), cheap IV
    is no reason to buy one. On 18 Dec an ETH bear put spread opened at a direction of +0.06, on cheap IV alone."""
    return [] if d * way >= MIN_DIRECTION else [(f"no {'uptrend' if way > 0 else 'downtrend'} to bet on", -100)]


def chasing(m: dict[str, Any], way: int) -> list[Part]:
    """A bet `way` (+1 up, -1 down) after that move has run: the 24h move past `CHASE_Z` expected moves. Over a year
    of 15m bars such a move ran on over the next 16-48h 42-54% of the time (ETH 42-44%): no edge left to buy, and
    on 18 Dec a bull call spread bought ETH's +10% day at its top."""
    z = m.get("z_24h")
    return [(f"24h move {z:+.2f} expected moves: already run, not chased", -100)] if z is not None and z * way > CHASE_Z else []


def expanding(m: dict[str, Any]) -> bool:
    return bool(m["rv_ratio"] and m["rv_ratio"] > 1.3)


def compressed(m: dict[str, Any]) -> bool:
    return bool(m["rv_ratio"] and m["rv_ratio"] < 0.75)


def near_pain(m: dict[str, Any]) -> bool:
    return bool(
        m["max_pain_distance_pct"] is not None and m["implied_move_pct"]
        and abs(m["max_pain_distance_pct"]) < 0.5 * m["implied_move_pct"]
    )


def analyze(bars: list[dict[str, Any]], spot: float, summary: dict[str, Any], gamma: str | None = None, forecast: float | None = None) -> dict[str, Any]:
    m = measure(bars, spot, summary, forecast)
    d, parts = direction(m)
    regime = label(m, d)
    notes = []
    if m["bars"] < 200:
        notes.append(f"only {m['bars']} stored 15m bars: realised volatility over 7 days is not measured yet")
    if not m["atm_iv"]:
        notes.append("no ATM implied volatility in the chain")
    return {
        "label": regime,
        "direction": round(d, 3),
        "direction_parts": parts,
        "metrics": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in m.items()},
        "gamma": gamma,
        "notes": notes,
    }
