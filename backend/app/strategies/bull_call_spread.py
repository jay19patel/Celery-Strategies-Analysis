"""Bull call spread: buy a near-the-money call, sell a higher one. A debit: the most it can lose is what it cost.

The scenario the sellers cannot take: a rising market while options are cheap against how far it moves
(IV under realised volatility, which is most hours: a credit has no edge then). Priced at the ask for the
call bought and the bid for the call sold; the assessment's "edge at realised vol" must clear it.
"""

from __future__ import annotations

from typing import Any

from app.market.options import OptionQuote
from app.options import regime as r
from app.options.strategies import BUYER_CHECKS, Picked, otm_by_delta, wing
from app.strategies._options import LONG_DELTAS, LongDeltaWings
from app.strategies.base import OptionStrategy


class BullCallSpread(OptionStrategy):
    name = "bull_call_spread"
    label = "Bull Call Spread"
    view, premium, risk = "bullish", "debit", "defined"
    summary = "Buy a near-the-money call, sell a higher call. Profits if price rises past the bought strike; risks only the debit."
    required_checks = BUYER_CHECKS
    Params = LongDeltaWings
    search = ("long_delta", LONG_DELTAS)

    def pick(self, quotes: list[OptionQuote], spot: float) -> Picked:
        bought = otm_by_delta(quotes, "call", spot, self.p.long_delta)
        return [(bought, "buy"), (wing(quotes, "call", bought.strike, spot * self.p.wing_width_pct / 100), "sell")] if bought else [(None, "")]

    def score(self, regime: dict[str, Any]) -> tuple[int, list[str]]:
        d = regime["direction"]
        return r.scored([
            *r.premium(regime["metrics"], False, 1.2),
            ("uptrend", d * 40 if d > 0 else 0),
            ("downtrend against a bullish spread", d * 45 if d < 0 else 0),
            *r.directionless(d, 1),
            *r.chasing(regime["metrics"], 1),
        ])
