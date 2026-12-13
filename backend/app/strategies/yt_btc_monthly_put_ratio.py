"""BTC monthly put ratio with a hedge on the next month, and one roll down when price nears the breakeven.

    SELL  `leg1_qty` (5)  x put   current monthly expiry   ATM - `leg1_otm_offset` (10,000)
    SELL  `leg2_qty` (4)  x put   current monthly expiry   ATM - `leg2_otm_offset` (11,000)
    BUY   `leg3_qty` (1)  x put   NEXT monthly expiry      ATM + `leg3_itm_offset` (2,000, in the money)

    ENTRY    only while the current monthly expiry is more than `min_dte_for_entry` (25) days away
    ADJUST   when spot falls to the put-side breakeven (+ `breakeven_trigger_buffer` points): buy back leg 1
             and sell `leg1_qty` puts on the current expiry `adjustment_roll_offset` (5,000) points
             lower, up to `max_adjustments` (1) times. Upside has no short call: there is nothing to defend there.
    EXIT     `profit_target_pct` of the premium, `exit_dte_threshold` days before the current expiry (3), or
             `max_loss_limit` (money, per set): whichever comes first

Risk, plainly: nine puts are sold against one bought. Below the lower strike the position loses nine
times what the hedge makes back, down to zero price, and one hedge put covers a small part of that. It
is sized on its worst case (`max_loss`, read at price zero) and that is large against the premium: with a
small account `risk_per_trade_pct` will refuse it. That refusal is the engine working, not a fault.

The breakeven is the price, below spot, at which the position's P&L at the CURRENT monthly expiry
is zero: the cash taken in so far (entries, closed legs' exits, less fees) plus the puts' value then.
The short puts are worth their intrinsic value; the hedge, which has a month left, is worth its
Black-Scholes value at the live IV of its own contract. Without that IV the hedge is valued at its
intrinsic value, which can only put the breakeven higher: the roll comes earlier, never later.

State machine (`State`, read from the persisted structure and legs; nothing else is stored):

    IDLE -> ENTERING -> ACTIVE_UNADJUSTED -> ADJUSTING -> ACTIVE_ADJUSTED -> EXITING -> CLOSED | STOPPED_OUT
                                                                  (any state) -> ERROR

ADJUSTING is "leg 1 is closed and its replacement is not open yet". The engine does the roll in two
steps, the buy-back first (`TradingService.adjust`), and `adjust()` here reads the legs: found in
ADJUSTING again (after a rejected order or a restart) it finishes the roll and never repeats it. The
hedge stays open throughout, so the position is never left less hedged than it was.

How the pieces fit — this file is the decision; see `yt_btc_multi_expiry.py` for the engine side:

    is_monthly / resolve_monthlies   pure: the listed expiries in, the current and next monthly out, with DTE
    strike_on                        pure: a target price snapped to the strike step, and it must be listed
    put_breakeven / cash_of          pure: the breakeven from the legs and the cash they have produced
    YtBtcMonthlyPutRatio             `expiry()` is the entry gate, `build()` the three legs, `adjust()` the roll
    Guard                            every 5 s: asks `adjust()`, then the exits (target, time, loss limit)
    TradingService                   entry (bought leg first, unwind on failure), `adjust`, close, P&L of all legs

Monthly expiries are the last Friday of the month at the exchange's settlement hour (Delta: 12:00 UTC,
`market.options.EXPIRY_HOUR_UTC`), read from the listings. Where to connect an exchange detail:
`is_monthly` (the monthly rule), `strike_step` (BTC monthly strikes), the contract multiplier
(`OptionQuote.contract_value`, read from the exchange's product).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field, model_validator

from app.core.models import Leg, Structure
from app.errors import Refused
from app.market.options import PERPETUALS, OptionQuote, atm_strike
from app.options.pricing import bs_price, intrinsic
from app.options.strategies import Plan, PlanLeg, leg_from_quote
from app.strategies._options import State, lifecycle, strike_on
from app.strategies.base import Adjustment, OptionContext, OptionStrategy, Params

log = logging.getLogger(__name__)
SCORE = 60  # a clock-driven structure: the DTE gate is its only entry rule, so it enters at the auto-trader's bar
GRID = 480  # price points the breakeven is searched over


def is_monthly(expiry: float) -> bool:
    """The last Friday of its month (UTC date): how Delta lists its monthly options."""
    day = datetime.fromtimestamp(expiry, UTC).date()
    return day.weekday() == 4 and (day + timedelta(days=7)).month != day.month


def dte(expiry: float, now: float) -> float:
    return (expiry - now) / 86_400


@dataclass(frozen=True)
class Monthlies:
    current: float
    next: float


def resolve_monthlies(listed: Iterable[float], now: float, min_dte: float) -> Monthlies | None:
    """The current monthly expiry (the nearest one ahead) and the next one, when the current one is more than
    `min_dte` days away. None when either is not listed."""
    monthlies = sorted(e for e in set(listed) if e > now and is_monthly(e))
    if len(monthlies) < 2 or dte(monthlies[0], now) <= min_dte:
        return None
    return Monthlies(monthlies[0], monthlies[1])


@dataclass(frozen=True)
class PutLeg:
    """A held put as the breakeven sees it."""

    strike: float
    sign: int  # +1 bought, -1 sold
    units: float  # in the underlying: lots x the contract multiplier
    expiry: float


def cash_of(legs: Sequence[Leg]) -> float:
    """Cash this structure has produced so far, in money: every entered leg's entry cash, every closed leg's exit
    cash, less every fee paid. A rolled leg's round trip is in it, which is what moves the breakeven."""
    total = 0.0
    for leg in legs:
        if leg.entry_price is None:
            continue
        sign, units = (1 if leg.side == "buy" else -1), leg.size * leg.contract_value
        total += -sign * leg.entry_price * units - leg.entry_fee
        if leg.exit_price is not None:
            total += sign * leg.exit_price * units - leg.exit_fee
    return total


def pnl_at(price: float, legs: Sequence[PutLeg], cash: float, current: float, hedge_iv: float | None) -> float:
    """The position's P&L if BTC is at `price` when the current monthly expires: `cash` plus the held puts' value —
    intrinsic for those that expire then, Black-Scholes for those with time left (intrinsic without an IV)."""
    total = cash
    for leg in legs:
        later = leg.expiry > current + 1
        value = bs_price("put", price, leg.strike, hedge_iv, (leg.expiry - current) / 3_600) if later and hedge_iv else intrinsic("put", leg.strike, price)
        total += leg.sign * value * leg.units
    return total


def put_breakeven(legs: Sequence[PutLeg], cash: float, spot: float, current: float, hedge_iv: float | None) -> float | None:
    """The highest price below the current high at which `pnl_at` is zero, searched downward on a grid and refined by
    bisection; None when the position is never in profit (no breakeven to defend)."""
    top = max(spot * 1.6, *(leg.strike * 1.2 for leg in legs))
    low = spot * 0.2
    prices = [top - (top - low) * i / GRID for i in range(GRID + 1)]
    values = [pnl_at(p, legs, cash, current, hedge_iv) for p in prices]
    for i in range(1, len(prices)):
        if values[i - 1] > 0 >= values[i]:
            hi, lo = prices[i - 1], prices[i]
            for _ in range(60):
                mid = (hi + lo) / 2
                if pnl_at(mid, legs, cash, current, hedge_iv) > 0:
                    hi = mid
                else:
                    lo = mid
            return (hi + lo) / 2
    return None


def breakeven(st: Structure, legs: list[Leg], quotes: list[OptionQuote], spot: float) -> float | None:
    """The put-side breakeven of an open structure from its legs: the held puts, the cash they have produced, and the
    live IV of the hedge (the held leg that expires after the structure's own expiry)."""
    held = [leg for leg in legs if leg.entry_price is not None and leg.exit_price is None]
    puts = [PutLeg(leg.strike, 1 if leg.side == "buy" else -1, leg.size * leg.contract_value, leg.expiry or st.expiry) for leg in held]
    hedge = next((leg for leg in held if (leg.expiry or st.expiry) > st.expiry), None)
    iv = next((q.iv for q in quotes if hedge is not None and q.symbol == hedge.symbol), None)
    return put_breakeven(puts, cash_of(legs), spot, st.expiry, iv)


def roll_state(st: Structure | None, legs: list[Leg]) -> State:
    """`lifecycle`, with an open structure told apart as unadjusted, half-way through a roll, or adjusted. Leg 1 and
    the legs that replaced it are the "line": indexes 0 and 3 up."""
    state = lifecycle(st, legs)
    if state is not State.ACTIVE:
        return state
    line = [leg for leg in legs if leg.idx == 0 or leg.idx >= 3]
    latest = max((leg.idx for leg in line), default=0)
    if not any(leg.idx == latest and leg.entry_price is not None and leg.exit_price is None for leg in line):
        return State.ADJUSTING  # the latest leg of the line is closed and nothing has replaced it
    return State.ACTIVE_UNADJUSTED if latest == 0 else State.ACTIVE_ADJUSTED


class PutRatioParams(Params):
    underlying: str = Field("BTC", description="Underlying traded")
    min_dte_for_entry: float = Field(25.0, ge=1, le=60, description="Enter only while the current monthly expiry is more than this many days away")
    leg1_qty: int = Field(5, ge=1, le=100, description="Lots sold: put, current monthly, ATM - leg1_otm_offset")
    leg1_otm_offset: float = Field(10_000.0, gt=0, le=60_000, description="Points below ATM for leg 1")
    leg2_qty: int = Field(4, ge=1, le=100, description="Lots sold: put, current monthly, ATM - leg2_otm_offset")
    leg2_otm_offset: float = Field(11_000.0, gt=0, le=60_000, description="Points below ATM for leg 2")
    leg3_qty: int = Field(1, ge=1, le=100, description="Lots bought: put, next monthly, ATM + leg3_itm_offset")
    leg3_itm_offset: float = Field(2_000.0, ge=0, le=60_000, description="Points above ATM for the hedge: in the money")
    adjustment_roll_offset: float = Field(5_000.0, gt=0, le=60_000, description="Leg 1 is rolled this many points lower")
    breakeven_trigger_buffer: float = Field(0.0, ge=0, le=60_000, description="Roll this many points before price reaches the breakeven")
    max_adjustments: int = Field(1, ge=0, le=5, description="Rolls allowed (0: never adjust)")
    strike_step: float = Field(1_000.0, gt=0, le=10_000, description="The exchange's strike increment strikes are snapped to")
    profit_target_pct: float = Field(50.0, ge=0, le=1000, description="Close at this % of the premium gained (0: none)")
    exit_dte_threshold: float = Field(3.0, ge=0, le=30, description="Close every leg this many days before the current expiry")
    max_loss_limit: float | None = Field(None, gt=0, description="Hard stop: close when one set's P&L is this much (money) below zero; none: no stop")
    max_sets: int = Field(1, ge=1, le=100, description="At most this many whole sets of the three lot counts (1: exactly as set)")

    @model_validator(mode="after")
    def _consistent(self) -> PutRatioParams:
        if self.underlying not in PERPETUALS:
            raise ValueError(f"underlying must be one of {', '.join(sorted(PERPETUALS))}")
        if self.leg2_otm_offset <= self.leg1_otm_offset:
            raise ValueError("leg2_otm_offset must be further out than leg1_otm_offset")
        if self.exit_dte_threshold >= self.min_dte_for_entry:
            raise ValueError("exit_dte_threshold must be below min_dte_for_entry")
        return self


class YtBtcMonthlyPutRatio(OptionStrategy):
    name = "yt_btc_monthly_put_ratio"
    label = "YT BTC Monthly Put Ratio"
    view, premium, risk = "bullish", "credit", "undefined"
    summary = "Sell 5 puts 10,000 and 4 puts 11,000 below ATM on the current monthly, hedged with 1 ITM put on the next; roll the 5 down 5,000 at the breakeven."
    # Priced at one expiry the usual seller checks (probability, credit/width, edge) mean nothing here: the hedge lives a month longer.
    required_checks = ("liquidity", "risk")
    edge_gated = False
    default_on = False  # a high-risk structure with no record: switch it on from the Strategies page
    once_per_expiry = True  # one entry per monthly cycle, however the first ends
    adjusts = True
    Params = PutRatioParams

    def _monthlies(self, ctx: OptionContext) -> Monthlies | None:
        return resolve_monthlies({q.expiry for q in ctx.quotes}, ctx.now, self.p.min_dte_for_entry)

    def expiry(self, ctx: OptionContext) -> float | None:
        found = self._monthlies(ctx) if ctx.underlying == self.p.underlying else None
        return found.current if found else None

    def expiry_note(self) -> str:
        return f"{self.p.underlying}: no current monthly expiry more than {self.p.min_dte_for_entry:g} days away with a next monthly listed after it"

    def score(self, regime: dict[str, Any]) -> tuple[int, list[str]]:
        return SCORE, [f"the current monthly expiry is more than {self.p.min_dte_for_entry:g} days away ({SCORE})"]

    def build(self, ctx: OptionContext, expiry: float) -> Plan | None:
        """The three contracts, each checked to be listed and priced. Refused with the missing contract named."""
        p = self.p
        found = self._monthlies(ctx)
        if found is None or found.current != expiry:
            raise Refused(self.expiry_note())
        current, later = ctx.chain(found.current), ctx.chain(found.next)
        centre = atm_strike(current, ctx.spot)
        if centre is None:
            raise Refused("no options on the current monthly expiry")
        picks: list[tuple[Any, str, int, str]] = []
        for chain_, target, side, lots, what in (
            (current, centre - p.leg1_otm_offset, "sell", p.leg1_qty, "current"), (current, centre - p.leg2_otm_offset, "sell", p.leg2_qty, "current"),
            (later, centre + p.leg3_itm_offset, "buy", p.leg3_qty, "next"),
        ):
            q = strike_on(chain_, "put", target, p.strike_step)
            if q is None:
                raise Refused(f"no put listed at {target:,.0f} on the {what} monthly expiry")
            picks.append((q, side, lots, what))
        legs: list[PlanLeg] = []
        for q, side, lots, _ in picks:
            leg = leg_from_quote(q, side, lots)
            if leg is None:
                raise Refused(f"{q.symbol} has no price to {side} at")
            legs.append(leg)
        plan = Plan(
            strategy=self.name, underlying=p.underlying, expiry=found.current, spot=ctx.spot, legs=tuple(legs),
            exit_at=found.current - p.exit_dte_threshold * 86_400, take_profit_pct=p.profit_target_pct, stop_loss_usd=p.max_loss_limit, max_qty=p.max_sets,
        )
        held = [PutLeg(x.strike, 1 if x.side == "buy" else -1, x.ratio * x.contract_value, x.expiry or found.current) for x in legs]
        cash = sum(-(1 if x.side == "buy" else -1) * x.price * x.ratio * x.contract_value for x in legs)
        be = put_breakeven(held, cash, ctx.spot, found.current, legs[2].iv)
        log.info("yt_btc_monthly_put_ratio entry %.1f DTE, put-side breakeven at expiry %s, spot %.2f",
                 dte(found.current, ctx.now), f"{be:,.0f}" if be else "none", ctx.spot)
        return plan

    def _at_breakeven(self, ctx: OptionContext, st: Structure, legs: list[Leg]) -> bool:
        be = breakeven(st, legs, ctx.quotes, ctx.spot)
        if be is None:
            return False
        trigger = be + self.p.breakeven_trigger_buffer
        if ctx.spot <= trigger:
            log.warning("yt_btc_monthly_put_ratio spot %.2f reached the put-side breakeven %.0f (trigger %.0f): rolling leg 1", ctx.spot, be, trigger)
        return ctx.spot <= trigger

    def adjust(self, ctx: OptionContext, st: Structure, legs: list[Leg]) -> Adjustment | None:
        """Roll leg 1 down once price reaches the breakeven; finish a roll that is half done. Everything is read from
        the legs, so asked again it never rolls twice. The replacement is checked to be listed, with a bid, BEFORE
        leg 1 is closed: a roll that could not be completed is not started."""
        p = self.p
        state = roll_state(st, legs)
        if state not in (State.ACTIVE_UNADJUSTED, State.ACTIVE_ADJUSTED, State.ADJUSTING):
            return None
        line = [leg for leg in legs if leg.idx == 0 or leg.idx >= 3]
        latest = max(leg.idx for leg in line)
        current = next(leg for leg in line if leg.idx == latest)
        if state is not State.ADJUSTING and (len({leg.idx for leg in line}) - 1 >= p.max_adjustments or not self._at_breakeven(ctx, st, legs)):
            return None
        target = strike_on(ctx.chain(st.expiry), "put", current.strike - p.adjustment_roll_offset, p.strike_step)
        new = leg_from_quote(target, "sell", p.leg1_qty) if target is not None and target.bid else None
        if new is None:
            log.warning("yt_btc_monthly_put_ratio no put with a bid at %s on the current expiry: roll not started", f"{current.strike - p.adjustment_roll_offset:,.0f}")
            return None
        why = f"leg 1 rolled from {current.strike:,.0f} to {new.strike:,.0f}"
        return Adjustment(reason=why, close=() if state is State.ADJUSTING else (current.idx,), open=(new,))
