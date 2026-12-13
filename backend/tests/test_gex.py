"""Gamma exposure, on books whose answer is known."""

from __future__ import annotations

import math
import time

import pytest

from app.market.options import OptionQuote
from app.options import gex


def quote(kind: str, strike: float, oi: float, hours: float = 24.0, iv: float = 0.5) -> OptionQuote:
    now = time.time()
    return OptionQuote(symbol=f"{kind[0].upper()}-BTC-{strike:.0f}-X", underlying="BTC", kind=kind, strike=strike,
                       expiry=now + hours * 3600, mark=1.0, bid=0.9, ask=1.1, iv=iv, oi=oi, at=now)


def test_gex_signs_walls_and_the_flip_follow_the_book() -> None:
    now = time.time()
    calls_heavy = gex.exposure([quote("call", 82_000, 50), quote("put", 78_000, 5)], 80_000, now)
    assert calls_heavy["regime"] == "positive" and calls_heavy["call_wall"] == 82_000 and calls_heavy["put_wall"] == 78_000
    puts_heavy = gex.exposure([quote("call", 84_000, 5), quote("put", 79_000, 80)], 80_000, now)
    assert puts_heavy["regime"] == "negative"
    assert puts_heavy["flip"] is not None and puts_heavy["flip"] > 80_000  # rally far enough and the calls take over
    # The number itself: gamma x OI x spot^2 x 1%.
    g = gex.bs_gamma(80_000, 80_000, 0.5, 24.0)
    one = gex.exposure([quote("call", 80_000, 2)], 80_000, now)
    assert one["net"] == pytest.approx(g * 2 * 80_000**2 * 0.01, rel=1e-6)
    assert math.isclose(g, math.exp(0) / math.sqrt(2 * math.pi) / (80_000 * 0.5 * math.sqrt(24 / 8760)), rel_tol=1e-2)


def test_nothing_with_gamma_is_said_plainly() -> None:
    assert not gex.exposure([quote("call", 82_000, 0)], 80_000, time.time())["ready"]
