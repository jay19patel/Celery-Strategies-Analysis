"""The market's state, read from daily bars with nothing from the future: the label of a day uses
that day's close and the days before it only (`label` of a prefix equals `label` of the whole).

    high_vol    20-day realised volatility in the top of its trailing year
    trend_up    the last 20 days moved mostly one way (efficiency ratio), up
    trend_down  ...down
    low_vol     volatility in the bottom of its trailing year, no trend
    range       everything else
    unknown     not a year of volatility readings yet
"""

from __future__ import annotations

import itertools
import math
from typing import Any

from app.discovery.config import Regimes
from app.market import resample

DAY = resample.seconds("1d")


def label(daily: list[dict[str, Any]], cfg: Regimes) -> dict[int, str]:
    """Bar time -> the regime known at that bar's close."""
    closes = [float(b["close"]) for b in daily]
    rets = [math.log(b / a) if a > 0 and b > 0 else 0.0 for a, b in itertools.pairwise(closes)]  # rets[k]: close k -> k+1
    vols: list[float | None] = [None] * len(closes)
    for i in range(cfg.vol_days, len(closes)):
        w = rets[i - cfg.vol_days:i]
        mean = sum(w) / len(w)
        vols[i] = math.sqrt(sum((r - mean) ** 2 for r in w) / (len(w) - 1) * 365)
    out: dict[int, str] = {}
    for i, bar in enumerate(daily):
        window = [v for v in vols[max(0, i - cfg.rank_days + 1): i + 1] if v is not None]
        if vols[i] is None or len(window) < cfg.min_readings:
            out[int(bar["time"])] = "unknown"
            continue
        rank = sum(v < vols[i] for v in window) / len(window)  # type: ignore[operator]
        path = sum(abs(closes[k] - closes[k - 1]) for k in range(i - cfg.trend_days + 1, i + 1))
        eff = abs(closes[i] - closes[i - cfg.trend_days]) / path if path > 0 else 0.0
        if rank >= cfg.high_vol_rank:
            out[int(bar["time"])] = "high_vol"
        elif eff >= cfg.trend_efficiency:
            out[int(bar["time"])] = "trend_up" if closes[i] > closes[i - cfg.trend_days] else "trend_down"
        elif rank <= cfg.low_vol_rank:
            out[int(bar["time"])] = "low_vol"
        else:
            out[int(bar["time"])] = "range"
    return out


def at_entry(labels: dict[int, str], opened: float) -> str:
    """The regime a trade that opened at `opened` was decided in: the last daily bar that had closed."""
    return labels.get(resample.bucket(opened, DAY) - DAY, "unknown")
