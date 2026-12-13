"""Multi-expiry intraday structure: a long straddle on the NEXT-day expiry, financed by a short strangle on
TODAY's (daily) expiry, held for the last hours of the daily and closed an hour before it settles.

    BUY   `long_call_lots` x  call   next-day expiry   at the money
    BUY   `long_put_lots`  x  put    next-day expiry   at the money
    SELL  `short_call_lots` x call   daily expiry      ATM + `otm_distance`
    SELL  `short_put_lots`  x put    daily expiry      ATM - `otm_distance`

    ENTRY   `entry_hours_before_expiry` +/- `entry_window_hours` before the daily expiry (default 4 to 5 h)
    EXIT    `exit_hours_before_expiry` before it (default 1 h): every leg closed at the market, shorts first
    ADJUST  never. Nothing here moves a leg; the only exits besides the clock are the guard's stop
            (`max_loss_limit_pct` of the debit) and the engine's own safety rules (kill switch, daily loss limit)

Why the risk is bounded: each short is covered by a longer-dated long of the same kind, at a strike no
further out, in a larger size (4 > 3). Such a long is always worth at least the short, so the pair can
never be worth less than nothing and the structure can lose only what it cost (the debit) and its fees.
That is what lets `assess` read a worst case for it, and what the "risk" check requires.

How the pieces fit — this file is only the decision:

    resolve_expiries / strike_on   pure: listed expiries and strikes in, the contracts out (no clock, no network)
    BtcMultiExpiry                 the strategy: `expiry()` is the entry window, `build()` the four legs as a `Plan`
    Plan (exit_at, take_profit_pct,
          stop_loss_pct, max_qty)  what this structure asks of the engine beyond its legs
    AutoTrader / TradingService    the cycle, the risk sizing, the gate, bought legs first, an unwind when a leg
                                   fails, one structure per request id (a repeated tick opens nothing twice)
    Guard                          the forced exit at `exit_at`, the stop, retries; a crash is recovered at start
    track / valuation              the P&L of all four legs, marked every 5 s, and the entry and exit reasons
    EventHub                       StructureOpened / StructureClosed / StructureError: the hook for notifications
    app.backtest.options           replays it on the recorded chains with the same exit time

Paper and live are the strategy's own switches on the Strategies page (`paper`, `live`), not a parameter here.

Times are epoch seconds (UTC): expiries are read as the exchange lists them (Delta India settles BTC at
12:00 UTC, `market.options.EXPIRY_HOUR_UTC`), so there is no timezone arithmetic to get wrong. The
"daily" expiry is the next one listed; the "next-day" one is the listing about 24 h after it.

Sizing: the lot counts are the structure's ratios, and the engine sizes whole sets of them on
`risk_per_trade_pct` of equity, never more than `max_sets` (default 1: exactly 4/4/3/3). If one set's
worst case is more than the risk budget, nothing trades: raise `risk_per_trade_pct`, not `max_sets`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import Field, model_validator

from app.errors import Refused
from app.market.options import PERPETUALS, OptionQuote
from app.options.strategies import Plan, PlanLeg, atm, leg_from_quote
from app.strategies.base import OptionContext, OptionStrategy, Params

SCORE = 60  # a clock-driven structure: the entry window is its only gate, so it enters at the auto-trader's bar
NEXT_DAY_GAP_HOURS = (20.0, 28.0)  # the next-day expiry lists about 24 h after the daily one


@dataclass(frozen=True)
class Expiries:
    daily: float
    next_day: float


def resolve_expiries(listed: Iterable[float], now: float, entry_from_hours: float, entry_to_hours: float) -> Expiries | None:
    """The daily and next-day expiry, when the daily one is inside the entry window.

    The daily expiry is the nearest one still ahead; it counts only while it is `entry_from_hours` to
    `entry_to_hours` away. The next-day one is the listing closest to 24 h after it."""
    upcoming = sorted({e for e in listed if e > now})
    if not upcoming or not entry_from_hours <= (upcoming[0] - now) / 3600 <= entry_to_hours:
        return None
    daily = upcoming[0]
    lo, hi = NEXT_DAY_GAP_HOURS
    later = [e for e in upcoming if lo <= (e - daily) / 3600 <= hi]
    return Expiries(daily, min(later, key=lambda e: abs((e - daily) / 3600 - 24))) if later else None


def strike_on(quotes: list[OptionQuote], kind: str, target: float, step: float) -> OptionQuote | None:
    """The listed `kind` option at `target` rounded to the strike step, or None when it is not listed."""
    want = round(target / step) * step
    return next((q for q in quotes if q.kind == kind and abs(q.strike - want) < 1e-6), None)


class MultiExpiryParams(Params):
    underlying: str = Field("BTC", description="Underlying traded")
    long_call_lots: int = Field(4, ge=1, le=100, description="Lots bought: ATM call, next-day expiry")
    long_put_lots: int = Field(4, ge=1, le=100, description="Lots bought: ATM put, next-day expiry")
    short_call_lots: int = Field(3, ge=1, le=100, description="Lots sold: call, daily expiry, ATM + otm_distance")
    short_put_lots: int = Field(3, ge=1, le=100, description="Lots sold: put, daily expiry, ATM - otm_distance")
    max_sets: int = Field(1, ge=1, le=100, description="At most this many whole sets of the four lot counts (1: exactly as set)")
    otm_distance: float = Field(1000.0, ge=0, le=20_000, description="Points the sold strikes sit beyond ATM")
    strike_step: float = Field(200.0, gt=0, le=5_000, description="The exchange's strike increment the sold strikes are rounded to")
    entry_hours_before_expiry: float = Field(4.5, ge=1.5, le=24, description="Enter this long before the daily expiry...")
    entry_window_hours: float = Field(0.5, ge=0.25, le=6, description="...give or take this (4.5 +/- 0.5 is 4 to 5 hours)")
    exit_hours_before_expiry: float = Field(1.0, ge=0.5, le=12, description="Close every leg this long before the daily expiry")
    max_loss_limit_pct: float = Field(100.0, gt=0, le=100, description="Circuit breaker: close at this % of the debit lost (100: only the premium)")
    take_profit_pct: float = Field(0.0, ge=0, le=1000, description="Close at this % of the debit gained (0: no take profit, exit on the clock)")

    @model_validator(mode="after")
    def _consistent(self) -> MultiExpiryParams:
        if self.underlying not in PERPETUALS:
            raise ValueError(f"underlying must be one of {', '.join(sorted(PERPETUALS))}")
        if self.exit_hours_before_expiry >= self.entry_hours_before_expiry - self.entry_window_hours:
            raise ValueError("the exit must come after the entry window closes: exit_hours_before_expiry is too large")
        return self


class BtcMultiExpiry(OptionStrategy):
    name = "btc_multi_expiry"
    label = "BTC Multi-Expiry"
    view, premium, risk = "volatile", "debit", "defined"
    summary = "Long ATM straddle on the next-day expiry, short 1,000-point strangle on today's, held for the last hours of the daily."
    # No `credit / width`, probability or edge check: all are priced at one expiry and this structure has two.
    required_checks = ("liquidity", "risk")
    edge_gated = False
    default_on = False  # a new rule with no record yet: switch it on from the Strategies page
    Params = MultiExpiryParams

    def _expiries(self, quotes: list[OptionQuote], now: float) -> Expiries | None:
        p = self.p
        window = (p.entry_hours_before_expiry - p.entry_window_hours, p.entry_hours_before_expiry + p.entry_window_hours)
        return resolve_expiries({q.expiry for q in quotes if q.underlying == p.underlying}, now, *window)

    def expiry(self, ctx: OptionContext) -> float | None:
        found = self._expiries(ctx.quotes, ctx.now) if ctx.underlying == self.p.underlying else None
        return found.daily if found else None

    def expiry_note(self) -> str:
        p = self.p
        return (f"{p.underlying}: not {p.entry_hours_before_expiry - p.entry_window_hours:g}-{p.entry_hours_before_expiry + p.entry_window_hours:g}h "
                "before a daily expiry that has a next-day expiry after it")

    def score(self, regime: dict[str, Any]) -> tuple[int, list[str]]:
        return SCORE, [f"inside the {self.p.entry_hours_before_expiry:g}h entry window before the daily expiry ({SCORE})"]

    def build(self, ctx: OptionContext, expiry: float) -> Plan | None:
        """The four contracts, each checked to be listed and priced, as one plan. Refused with the missing
        contract named, so the decision log says which strike was not there."""
        p = self.p
        found = self._expiries(ctx.quotes, ctx.now)
        if found is None or found.daily != expiry:
            raise Refused(self.expiry_note())
        both = atm(ctx.chain(found.next_day), ctx.spot)
        if both is None:
            raise Refused("no priced ATM call and put on the next-day expiry")
        centre = both[0].strike
        daily = ctx.chain(found.daily)
        short_call = strike_on(daily, "call", centre + p.otm_distance, p.strike_step)
        short_put = strike_on(daily, "put", centre - p.otm_distance, p.strike_step)
        if short_call is None:
            raise Refused(f"no call listed at {centre + p.otm_distance:,.0f} on the daily expiry")
        if short_put is None:
            raise Refused(f"no put listed at {centre - p.otm_distance:,.0f} on the daily expiry")
        picks = [(both[0], "buy", p.long_call_lots), (both[1], "buy", p.long_put_lots), (short_call, "sell", p.short_call_lots), (short_put, "sell", p.short_put_lots)]
        legs: list[PlanLeg] = []
        for q, side, lots in picks:
            leg = leg_from_quote(q, side, lots)
            if leg is None:
                raise Refused(f"{q.symbol} has no price to {'buy' if side == 'buy' else 'sell'} at")
            legs.append(leg)
        return Plan(
            strategy=self.name, underlying=p.underlying, expiry=found.daily, spot=ctx.spot, legs=tuple(legs),
            exit_at=found.daily - p.exit_hours_before_expiry * 3600, take_profit_pct=p.take_profit_pct,
            stop_loss_pct=p.max_loss_limit_pct, max_qty=p.max_sets,
        )
