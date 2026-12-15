"""Shared by the option-structure strategies: the strike-rule params, the strike lookup and the
lifecycle state. Not a strategy (leading "_")."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from app.core.models import Leg, Structure
from app.market.options import OptionQuote
from app.strategies.base import OptionParams


def strike_on(quotes: list[OptionQuote], kind: str, target: float, step: float) -> OptionQuote | None:
    """The listed `kind` option at `target` rounded to the strike step, or None when it is not listed."""
    want = round(target / step) * step
    return next((q for q in quotes if q.kind == kind and abs(q.strike - want) < 1e-6), None)


class State(StrEnum):
    """Where a strategy's trade is in its life. Never stored on its own: it is read from the structure and its
    legs, which the engine persists, so a restart can only ever find the state the database holds."""

    IDLE = "IDLE"  # no structure
    ENTERING = "ENTERING"  # the legs are being filled, bought ones first
    ACTIVE = "ACTIVE"
    ACTIVE_UNADJUSTED = "ACTIVE_UNADJUSTED"  # (a strategy that adjusts) open, as entered
    ADJUSTING = "ADJUSTING"  # (a strategy that adjusts) a roll is half done: the old leg is closed, the new one is not open
    ACTIVE_ADJUSTED = "ACTIVE_ADJUSTED"
    EXITING = "EXITING"  # being closed, sold legs bought back first
    CLOSED = "CLOSED"
    STOPPED_OUT = "STOPPED_OUT"  # closed by the stop
    ERROR = "ERROR"  # a leg failed or its outcome is unknown: the guard gets it flat


def lifecycle(st: Structure | None, legs: list[Leg]) -> State:
    """The state of `st` from what is persisted."""
    if st is None:
        return State.IDLE
    if st.status == "opening":
        return State.ENTERING
    if st.status == "closing":
        return State.EXITING
    if st.status == "closed":
        return State.STOPPED_OUT if st.close_reason.startswith(("stop loss", "trailing stop")) else State.CLOSED
    if st.status in ("error", "failed"):
        return State.ERROR
    return State.ACTIVE


# What a strike-rule strategy searches (`OptionStrategy.search`): from 0.10 to 0.30 |delta| a short strike sits at 70-90%
# odds of expiring out of the money; a butterfly's wings and a debit spread's bought strike over the same kind of span.
SHORT_DELTAS = (0.10, 0.14, 0.18, 0.22, 0.26, 0.30)
WING_WIDTHS = (1.0, 2.0, 3.0)
LONG_DELTAS = (0.35, 0.45, 0.55)


class ShortDelta(OptionParams):
    short_delta: float = Field(0.18, ge=0.05, le=0.45, description="|delta| of the sold strikes")


class LongDelta(OptionParams):
    long_delta: float = Field(0.45, ge=0.2, le=0.6, description="|delta| of the bought strike")


class Wings(OptionParams):
    wing_width_pct: float = Field(2.0, ge=0.25, le=15, description="Protective wings this % of spot beyond the short strike")


class ShortDeltaWings(ShortDelta, Wings):
    pass


class LongDeltaWings(LongDelta, Wings):
    wing_width_pct: float = Field(2.0, ge=0.25, le=15, description="The sold strike this % of spot beyond the bought one")
