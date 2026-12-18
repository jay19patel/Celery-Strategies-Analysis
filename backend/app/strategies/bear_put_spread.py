"""Bear put spread: buy a near-the-money put, sell a lower one. A debit: the most it can lose is what it cost.

The mirror of the bull call spread: a falling market while options are cheap against how far it moves.
"""

from __future__ import annotations

from typing import Any

from app.market.options import OptionQuote
from app.options import regime as r
from app.options.strategies import BUYER_CHECKS, Picked, otm_by_delta, wing
from app.strategies._options import LONG_DELTAS, LongDeltaWings
from app.strategies.base import OptionStrategy


class BearPutSpread(OptionStrategy):
    name = "bear_put_spread"
    label = "Bear Put Spread"
    view, premium, risk = "bearish", "debit", "defined"
    summary = "Buy a near-the-money put, sell a lower put. Profits if price falls past the bought strike; risks only the debit."
    required_checks = BUYER_CHECKS
    Params = LongDeltaWings
    search = ("long_delta", LONG_DELTAS)

    def pick(self, quotes: list[OptionQuote], spot: float) -> Picked:
        bought = otm_by_delta(quotes, "put", spot, self.p.long_delta)
        return [(bought, "buy"), (wing(quotes, "put", bought.strike, spot * self.p.wing_width_pct / 100), "sell")] if bought else [(None, "")]

    def score(self, regime: dict[str, Any]) -> tuple[int, list[str]]:
        d = regime["direction"]
        return r.scored([
            *r.premium(regime["metrics"], False, 1.2),
            ("downtrend", -d * 40 if d < 0 else 0),
            ("uptrend against a bearish spread", -d * 45 if d > 0 else 0),
            *r.directionless(d, -1),
            *r.chasing(regime["metrics"], -1),
        ])
