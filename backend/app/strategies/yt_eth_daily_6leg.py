"""ETH daily-expiry six-leg selling structure, entered in the last 45 minutes before the daily expiry and
held to settlement.

    BUY   `atm_buy_qty`        x call   ATM
    BUY   `atm_buy_qty`        x put    ATM
    SELL  `inner_otm_sell_qty` x call   ATM + `inner_otm_distance`   (10)
    SELL  `inner_otm_sell_qty` x put    ATM - `inner_otm_distance`
    SELL  `outer_otm_sell_qty` x call   ATM + `outer_otm_distance`   (20)
    SELL  `outer_otm_sell_qty` x put    ATM - `outer_otm_distance`

    ENTRY   `entry_minutes_before_expiry` (45) +/- `entry_tolerance_minutes` before the daily expiry
    EXIT    `exit_minutes_before_expiry` before it; 0 (the default) is the settlement itself
    ADJUST  never. The only exits besides the clock are the guard's stop at `max_loss_limit` (money, per set)
            and the engine's own safety rules (kill switch, daily loss limit, drawdown stop)

Payoff at expiry, per kind, with K the ATM strike and d the distance past it (calls; puts mirror it):
the long ATM option gains 1 for every point through K, the inner short takes it back past K+10 and the
outer short past K+20. So the structure earns most in the band between the shorts' strikes, gives
the credit back through it, and past K+20 is net SHORT one call and one put with no wing: upside loss
is unlimited and downside loss runs to zero. That is why it is sized on a stress move, not on a stop,
and why the engine refuses it on real money (no bounded loss).

The last 45 minutes carry the most gamma of the day and the strikes can pin: a few points of ETH
move the ATM longs and the near shorts by almost their whole value. `gamma_note` puts the structure's
net delta, net gamma and the nearest short strike's distance from spot in the log at build time.

How the pieces fit — this file is only the decision (see `yt_btc_multi_expiry.py` for the engine side):

    resolve_expiry / strike_on   pure: listed expiries and strikes in, the contracts out (no clock, no network)
    YtEthDaily6Leg               the strategy: `expiry()` is the entry window, `build()` the six legs as a `Plan`
    AutoTrader / TradingService  the cycle, risk sizing on a stress move, the gate, bought legs first, an unwind
                                 when a leg fails, one structure per request id, once per expiry (database)
    Guard                        marks all six legs every 5 s, the stop, settlement at expiry
    track / valuation            MTM and realised P&L of every leg, fees (with GST) and slippage included
    EventHub                     StructureOpened / StructureClosed / StructureError: the hook for notifications

Paper and live are the strategy's own switches on the Strategies page (`paper`, `live`), not parameters.
Times are epoch seconds (UTC), read from the exchange's listings (Delta settles ETH daily options at
12:00 UTC, `market.options.EXPIRY_HOUR_UTC`): there is no timezone arithmetic to wire. The strike
step (`strike_step`, default 10) is the one exchange detail to confirm for ETH.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from pydantic import Field, model_validator

from app.errors import Refused
from app.market.options import PERPETUALS
from app.options.strategies import Plan, PlanLeg, atm, leg_from_quote
from app.strategies._options import strike_on
from app.strategies.base import OptionContext, OptionStrategy, Params

log = logging.getLogger(__name__)
SCORE = 60  # a clock-driven structure: the entry window is its only gate, so it enters at the auto-trader's bar


def resolve_expiry(listed: Iterable[float], now: float, from_minutes: float, to_minutes: float) -> float | None:
    """The daily expiry: the nearest one still ahead, while it is `from_minutes` to `to_minutes` away."""
    upcoming = [e for e in listed if e > now]
    nearest = min(upcoming, default=None)
    return nearest if nearest is not None and from_minutes <= (nearest - now) / 60 <= to_minutes else None


def gamma_note(plan: Plan) -> str:
    """The structure's net delta and gamma (per unit of the underlying, from the legs' own greeks) and how far
    the nearest short strike sits from spot: the numbers that say how hard the last minutes can hit."""
    sign = lambda leg: 1 if leg.side == "buy" else -1  # noqa: E731
    delta = sum(sign(leg) * leg.ratio * (leg.delta or 0.0) * leg.contract_value for leg in plan.legs)
    gamma = sum(sign(leg) * leg.ratio * (leg.gamma or 0.0) * leg.contract_value for leg in plan.legs)
    nearest = min((abs(leg.strike - plan.spot) for leg in plan.legs if leg.side == "sell"), default=0.0)
    return f"net delta {delta:+.4f}, net gamma {gamma:+.6f}, nearest short strike {nearest:,.0f} points from {plan.spot:,.2f}"


class DailySixLegParams(Params):
    underlying: str = Field("ETH", description="Underlying traded")
    entry_minutes_before_expiry: float = Field(45.0, ge=5, le=720, description="Enter this long before the daily expiry...")
    entry_tolerance_minutes: float = Field(10.0, ge=1, le=120, description="...give or take this (wider than the 15-minute cycle, or a tick can miss it)")
    exit_minutes_before_expiry: float = Field(0.0, ge=0, le=600, description="Close at the market this long before expiry (0: hold to settlement)")
    atm_buy_qty: int = Field(1, ge=1, le=100, description="Lots bought at the money, a call and a put")
    inner_otm_sell_qty: int = Field(1, ge=1, le=100, description="Lots sold at the inner strikes, a call and a put")
    inner_otm_distance: float = Field(10.0, gt=0, le=2_000, description="Points the inner sold strikes sit beyond ATM")
    outer_otm_sell_qty: int = Field(1, ge=1, le=100, description="Lots sold at the outer strikes, a call and a put")
    outer_otm_distance: float = Field(20.0, gt=0, le=4_000, description="Points the outer sold strikes sit beyond ATM")
    strike_step: float = Field(10.0, gt=0, le=1_000, description="The exchange's strike increment the strikes are rounded to")
    max_sets: int = Field(1, ge=1, le=100, description="At most this many whole sets of the six lot counts (1: exactly as set)")
    min_pop_pct: float = Field(55.0, ge=0, le=95, description="Probability of profit the engine's seller gate asks for (the profit zone is two bands, so it is often near 50)")
    max_loss_limit: float | None = Field(None, gt=0, description="Circuit breaker: close when the P&L of one set is this much (money) below zero; none: no stop")

    @model_validator(mode="after")
    def _consistent(self) -> DailySixLegParams:
        if self.underlying not in PERPETUALS:
            raise ValueError(f"underlying must be one of {', '.join(sorted(PERPETUALS))}")
        if self.outer_otm_distance <= self.inner_otm_distance:
            raise ValueError("outer_otm_distance must be beyond inner_otm_distance")
        if self.exit_minutes_before_expiry >= self.entry_minutes_before_expiry - self.entry_tolerance_minutes:
            raise ValueError("the exit must come after the entry window closes: exit_minutes_before_expiry is too large")
        return self


class YtEthDaily6Leg(OptionStrategy):
    name = "yt_eth_daily_6leg"
    label = "YT ETH Daily 6-Leg"
    view, premium, risk = "neutral", "credit", "undefined"
    summary = "Long ATM straddle with two short strangles at +/-10 and +/-20, entered 45 minutes before the daily expiry and held to settlement."
    default_on = False  # a new rule with no record yet: switch it on from the Strategies page
    once_per_expiry = True  # one entry in the last-45-minute window, however the first ends
    Params = DailySixLegParams

    def expiry(self, ctx: OptionContext) -> float | None:
        if ctx.underlying != self.p.underlying:
            return None
        p = self.p
        return resolve_expiry({q.expiry for q in ctx.quotes}, ctx.now, p.entry_minutes_before_expiry - p.entry_tolerance_minutes,
                              p.entry_minutes_before_expiry + p.entry_tolerance_minutes)

    def expiry_note(self) -> str:
        p = self.p
        return (f"{p.underlying}: not {p.entry_minutes_before_expiry - p.entry_tolerance_minutes:g}-"
                f"{p.entry_minutes_before_expiry + p.entry_tolerance_minutes:g} minutes before the daily expiry")

    def score(self, regime: dict[str, Any]) -> tuple[int, list[str]]:
        p = self.p
        return SCORE, [
            f"inside the last {p.entry_minutes_before_expiry:g} minutes before the daily expiry ({SCORE})",
            f"gamma and pin risk are at their daily peak: net short one call and one put beyond +/-{p.inner_otm_distance + p.outer_otm_distance:g}",
        ]

    def build(self, ctx: OptionContext, expiry: float) -> Plan | None:
        """The six contracts, each checked to be listed and priced, as one plan. Refused with the missing
        contract named, so the decision log says which strike was not there."""
        p = self.p
        chain = ctx.chain(expiry)
        both = atm(chain, ctx.spot)
        if both is None:
            raise Refused("no priced ATM call and put on the daily expiry")
        centre = both[0].strike
        picks: list[tuple[Any, str, int]] = [(both[0], "buy", p.atm_buy_qty), (both[1], "buy", p.atm_buy_qty)]
        for distance, qty in ((p.inner_otm_distance, p.inner_otm_sell_qty), (p.outer_otm_distance, p.outer_otm_sell_qty)):
            for kind, sign in (("call", 1), ("put", -1)):
                q = strike_on(chain, kind, centre + sign * distance, p.strike_step)
                if q is None:
                    raise Refused(f"no {kind} listed at {centre + sign * distance:,.0f} on the daily expiry")
                picks.append((q, "sell", qty))
        legs: list[PlanLeg] = []
        for q, side, lots in picks:
            leg = leg_from_quote(q, side, lots)
            if leg is None:
                raise Refused(f"{q.symbol} has no price to {side} at")
            legs.append(leg)
        plan = Plan(
            strategy=self.name, underlying=p.underlying, expiry=expiry, spot=ctx.spot, legs=tuple(legs),
            exit_at=expiry - p.exit_minutes_before_expiry * 60, stop_loss_usd=p.max_loss_limit, max_qty=p.max_sets,
        )
        log.info("yt_eth_daily_6leg last-minutes gamma/pin risk: %s", gamma_note(plan))
        return plan
