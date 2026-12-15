"""The only code that opens and closes positions — auto-trader and dashboard alike.

A structure is opened leg by leg, **bought legs first**, so a sold option is never on the book
without its protection; it is closed **sold legs first** (bought back) for the same reason. If a leg
fails, the legs already filled are unwound and the structure is recorded as failed, never left half
built without saying so. A timeout is not a rejection: the order is looked up by its
client_order_id, never resent; while its outcome is unknown the structure is `error` and the broker
takes no new entry until it is resolved.

Every refusal is a `Refused` naming the rule. All state changes run under one lock, so the
auto-trader, the guard and a dashboard click can never interleave on the same structures.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from datetime import UTC, datetime
from typing import Any

from sqlmodel import col, func, select

from app.brokers.base import Broker, Fill, LegOrder
from app.core.db import session
from app.core.events import EventHub
from app.core.models import Bar, Leg, OrderRecord, Structure
from app.errors import BrokerError, BrokerTimeout, NotFound, Refused
from app.market import resample
from app.market.feed import MarketFeed
from app.market.options import OPTION_SLIPPAGE, PERP_SLIPPAGE, PERPETUALS, UNDERLYING_OF
from app.options.assess import (
    CREDIT_STOP_LOSS_PCT,
    CREDIT_TAKE_PROFIT_PCT,
    DEBIT_STOP_LOSS_PCT,
    DEBIT_TAKE_PROFIT_PCT,
    leg_fee,
    unit_risk,
)
from app.options.pricing import LegSpec, analyze, intrinsic, margin_required, net_premium
from app.options.strategies import Plan, describe
from app.settings import Settings
from app.strategies import registry
from app.strategies.base import DEFAULT_HOLD_HOURS, Adjustment
from app.trading import edge, track
from app.trading.desk import Desk
from app.trading.risk import (
    AUTO_SOURCES,
    direction,
    halt_reason,
    kill_state,
    per_strategy,
    portfolio_refusal,
    reconcile_reason,
    set_kill,
    trading_day,
)

log = logging.getLogger(__name__)
ENTRY_SLACK = 0.05  # an entry fills at most 5% worse than the quote it was priced at, or not at all
CLOSE_SLACK = 0.15  # a close accepts more: a position left open is the worse outcome
UNWIND_SLACK = 0.25
RESOLVE_DELAYS = (1.0, 3.0, 10.0)
HELD = ("opening", "open", "closing", "error")
MIN_MANUAL_HOURS = 0.5
SETTLE_LIVE_SECONDS = 300  # settled within this of expiry, the live index is the settlement price
# A perpetual's book is deep: an entry at most 0.2% through the touch, a close at most 1%.
PERP_ENTRY_SLACK = 0.002
# The trailing stop, in units of the trade's own risk R (entry to the strategy's stop): from 1R in
# profit the stop is at least break-even and keeps at least `TRAIL_LOCK` of the best gain past break-even, and it
# follows the best mark 1R behind it (which keeps more once the gain passes 2R), in steps of
# 0.25R so an exchange-held stop is not re-placed on every tick. It only ever tightens.
TRAIL_START_R, TRAIL_DISTANCE_R, TRAIL_STEP_R = 1.0, 1.0, 0.25
# A stop fills past its trigger (the touch, then the 3 s between checks): 9 of 11 "break-even" trailed exits on
# 12-14/15 booked -0.03R, the fees were covered but not this. The break-even clears it too (the backtest charges the same).
TRAIL_SLIPPAGE = 0.0005
# The owner's rule: a trade that has shown a profit never gives back more than half of it. Backtested on 6 months of
# 5m/15m BTC and ETH it raised the win rate (28% -> 42%, 39% -> 50%) at about -0.02R a trade, fewer runs to the target:
# within the noise. 0.6 and 0.7 cost more.
TRAIL_LOCK = 0.5
PERP_CLOSE_SLACK = 0.01
MARGIN_TARGET_MAX_RISK_PCT = 2.0  # with a margin target, the most one stop may cost, % of equity: a wide stop buys a smaller position
VOL_BARS = 366 * 96  # a year of 15m bars, the stored series' whole depth
TRADE_MARGIN_PCT = 25.0  # the most of the available margin one perpetual position may take


def is_perp(symbol: str) -> bool:
    return symbol in UNDERLYING_OF


def is_directional(st: Structure) -> bool:
    """A position on the perpetual, closed at its strategy's levels rather than on P&L."""
    return st.stop_price is not None


def held_to_settlement(st: Structure) -> bool:
    """A credit whose loss is capped (spreads, condors, butterflies): the guard leaves it to expiry."""
    return st.entry_cash > 0 and st.max_loss is not None and not is_directional(st)


def label_of(st: Structure, legs: list[Leg] | None = None) -> str:
    if name := registry.label(st.strategy):
        return name
    if is_directional(st):
        return "Perpetual"
    if legs is None:
        with session() as s:
            legs = list(s.exec(select(Leg).where(Leg.structure_id == st.id).order_by(Leg.idx)).all())
    return describe(legs)


def _version(strategy: str) -> int | None:
    cls = registry.get(strategy)
    return cls.version if cls else None


def structure_id(broker: str, request_id: str) -> str:
    """One structure per broker and request: a retried click or a re-run decision opens nothing twice."""
    return "s" + hashlib.sha256(f"{broker}:{request_id}".encode()).hexdigest()[:11]


def stop_cid(st: Structure) -> str:
    """The client order id of the stop a position leaves with the exchange. Each trailing move places a
    new one, so the id carries the move count: an exchange will not take one id twice."""
    return f"{st.id}{st.stop_moves}k"


def leg_sign(side: str) -> int:
    return 1 if side == "buy" else -1




def exit_thresholds(st: Structure) -> tuple[float | None, float | None]:
    """The P&L at which the guard takes profit and stops out. A credit takes profit at a share of its
    maximum profit and stops at a multiple of the credit; a debit at shares of what it cost. A
    directional position's are what its target and stop prices are worth."""
    if is_directional(st):
        return st.max_profit, None if st.max_loss is None else -st.max_loss
    take = lambda base: base * st.take_profit_pct / 100 if st.take_profit_pct > 0 else None  # noqa: E731  0: the strategy takes none
    stop = lambda base: -st.loss_limit_usd if st.loss_limit_usd else -base * st.stop_loss_pct / 100  # noqa: E731  a money limit wins
    if st.entry_cash > 0:
        base = st.max_profit if st.max_profit is not None else st.entry_cash
        return take(base), stop(st.entry_cash)
    if st.entry_cash < 0:
        return take(-st.entry_cash), stop(-st.entry_cash)
    return None, None


def ratios(daily: list[float]) -> dict[str, float | None]:
    """Sharpe and Sortino of the daily P&L, annualised over a 365-day market. Measured on P&L, not
    returns, so they compare days with each other; days without a closed trade are not counted."""
    n = len(daily)
    if n < 2:
        return {"sharpe": None, "sortino": None}
    mean = sum(daily) / n
    sd = math.sqrt(sum((d - mean) ** 2 for d in daily) / (n - 1))
    down = math.sqrt(sum(min(d, 0.0) ** 2 for d in daily) / n)
    year = math.sqrt(365)
    return {
        "sharpe": round(mean / sd * year, 2) if sd > 0 else None,
        "sortino": round(mean / down * year, 2) if down > 0 else None,
    }


class TradingService:
    def __init__(self, feed: MarketFeed, desk: Desk, brokers: dict[str, Broker], settings: Any, hub: EventHub) -> None:
        self.feed = feed
        self.desk = desk
        self.brokers = brokers
        self.settings: Any = settings  # () -> Settings
        self.hub = hub
        self.lock = asyncio.Lock()
        self._vol: dict[str, tuple[int, tuple[float, str]]] = {}  # underlying -> (newest 15m bar, vol_scale)

    def book(self, symbol: str) -> tuple[float | None, float | None, float] | None:
        """(bid, ask, mark) for an option contract or a perpetual, or None when it is not fresh."""
        if is_perp(symbol):
            perp = self.feed.perp(UNDERLYING_OF[symbol])
            if perp is None:
                return None
            return perp.stats.get("bid") or None, perp.stats.get("ask") or None, perp.mark
        q = self.feed.quote(symbol)
        return (q.bid, q.ask, q.mark) if q and q.mark else None

    def slippage(self, symbol: str) -> float:
        return PERP_SLIPPAGE if is_perp(symbol) else OPTION_SLIPPAGE

    # -- reads ---------------------------------------------------------------------------------

    @staticmethod
    def _load(sid: str) -> tuple[Structure, list[Leg]]:
        with session() as s:
            st = s.get(Structure, sid)
            if st is None:
                raise NotFound(f"no structure {sid}")
            legs = list(s.exec(select(Leg).where(Leg.structure_id == sid).order_by(Leg.idx, Leg.id)).all())
        return st, legs

    def structures(self, status: str = "", broker: str = "", limit: int = 200) -> list[dict[str, Any]]:
        with session() as s:
            q = select(Structure)
            if status == "open":
                q = q.where(col(Structure.status).in_(HELD))
            elif status:
                q = q.where(Structure.status == status)
            if broker:
                q = q.where(Structure.broker == broker)
            rows = s.exec(q.order_by(col(Structure.opened_at).desc()).limit(min(max(limit, 1), 1000))).all()
            ids = [r.id for r in rows]
            legs = s.exec(select(Leg).where(col(Leg.structure_id).in_(ids)).order_by(Leg.idx, Leg.id)).all() if ids else []
        by_id: dict[str, list[Leg]] = {}
        for leg in legs:
            by_id.setdefault(leg.structure_id, []).append(leg)
        return [self.view(st, by_id.get(st.id, [])) for st in rows]

    def structure(self, sid: str) -> dict[str, Any]:
        st, legs = self._load(sid)
        with session() as s:
            orders = s.exec(select(OrderRecord).where(OrderRecord.structure_id == sid).order_by(OrderRecord.created_at)).all()
        return self.view(st, legs) | {"orders": [o.model_dump() for o in orders]}

    def orders(self, broker: str = "", limit: int = 300, since: float = 0.0, until: float = 0.0) -> list[dict[str, Any]]:
        with session() as s:
            q = select(OrderRecord)
            if broker:
                q = q.where(OrderRecord.broker == broker)
            if since:
                q = q.where(col(OrderRecord.created_at) >= since)
            if until:
                q = q.where(col(OrderRecord.created_at) < until)
            return [o.model_dump() for o in s.exec(q.order_by(col(OrderRecord.created_at).desc()).limit(min(max(limit, 1), 2000))).all()]

    def order_page(self, broker: str = "", status: str = "", page: int = 1, size: int = 20) -> dict[str, Any]:
        """One page of orders, newest first, and how many match: the database does the counting and
        the slicing, so a long history is never sent to be paged in the browser."""
        size = min(max(size, 1), 100)
        q, n = select(OrderRecord), select(func.count()).select_from(OrderRecord)
        for field, value in ((OrderRecord.broker, broker), (OrderRecord.status, status)):
            if value:
                q, n = q.where(field == value), n.where(field == value)
        with session() as s:
            total = s.exec(n).one()
            pages = max(1, -(-total // size))
            page = min(max(page, 1), pages)
            rows = s.exec(q.order_by(col(OrderRecord.created_at).desc()).offset((page - 1) * size).limit(size)).all()
            return {"rows": [o.model_dump() for o in rows], "total": total, "page": page, "pages": pages, "size": size}

    def valuation(self, st: Structure, legs: list[Leg]) -> dict[str, Any]:
        """What closing every held leg now would book — at the bid for a long, the ask for a short, net
        of every fee — and the same at the marks. The guard acts on the first; it never books a
        'profit' the order book would not pay."""
        book = mid = sum(-leg_sign(leg.side) * (leg.entry_price or 0) * leg.size * leg.contract_value - leg.entry_fee for leg in legs if leg.entry_price is not None)
        entry_fees = sum(leg.entry_fee for leg in legs if leg.entry_price is not None)
        exit_fees = 0.0  # what closing the held legs would be charged
        missing: list[str] = []
        spot = self.feed.spot(st.underlying) or 0.0
        for leg in legs:
            if leg.entry_price is None:
                continue
            units = leg.size * leg.contract_value
            if leg.exit_price is not None:
                cash = leg_sign(leg.side) * leg.exit_price * units - leg.exit_fee
                book += cash
                mid += cash
                entry_fees += leg.exit_fee  # booked already: a fee paid, not one to come
                continue
            quote = self.book(leg.symbol)
            if quote is None:
                missing.append(leg.symbol)
                continue
            bid, ask, mark = quote
            slip = self.slippage(leg.symbol)
            price = (bid or mark * (1 - slip)) if leg.side == "buy" else (ask or mark * (1 + slip))
            fee = leg_fee(price, units, spot, self.desk.cached_fee(leg.symbol))
            exit_fees += fee
            book += leg_sign(leg.side) * price * units - fee
            mid += leg_sign(leg.side) * mark * units
        return {
            "pnl": None if missing else round(book, 6), "pnl_mid": None if missing else round(mid, 6), "missing": missing, "spot": spot or None,
            # The parts of `pnl`: fees already paid, fees closing would charge. `pnl_mid` is at the marks
            # net of fees paid only, so the rest of the gap to `pnl` is what the bid/ask spread costs.
            "fees_paid": round(entry_fees, 6), "exit_fees": None if missing else round(exit_fees, 6),
        }

    def greeks(self, legs: list[Leg]) -> dict[str, float] | None:
        """Delta, gamma, theta and vega of the legs still held, in the underlying's units: None when
        any held option has no fresh quote, so a part is never shown as the whole."""
        out = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
        for leg in legs:
            if leg.entry_price is None or leg.exit_price is not None:
                continue
            units = leg_sign(leg.side) * leg.size * leg.contract_value
            if is_perp(leg.symbol):
                out["delta"] += units
                continue
            q = self.feed.quote(leg.symbol)
            if q is None or None in (q.delta, q.gamma, q.theta, q.vega):
                return None
            for k in out:
                out[k] += units * getattr(q, k)
        return {k: round(v, 6) for k, v in out.items()}

    def _ways(self, held: list[Structure]) -> dict[str, int]:
        """Which way each held automatic structure points, from its net delta per lot now: 0 when a
        held option has no fresh quote — unknown counts as neither way, the heat cap still holds it."""
        out = {}
        for st in held:
            if st.source not in AUTO_SOURCES:
                continue
            legs = self._load(st.id)[1]
            g = self.greeks(legs)
            out[st.id] = direction(g["delta"] / (st.qty * legs[0].contract_value)) if g and legs and st.qty else 0
        return out

    def view(self, st: Structure, legs: list[Leg]) -> dict[str, Any]:
        tp, sl = exit_thresholds(st)
        live = self.valuation(st, legs) if st.status in HELD else None
        out_legs = []
        for leg in legs:
            q = self.book(leg.symbol) if st.status in HELD else None
            out_legs.append(leg.model_dump() | {"bid": q[0] if q else None, "ask": q[1] if q else None, "mark": q[2] if q else None})
        held = held_to_settlement(st)
        return st.model_dump() | self._exits(st, legs, held) | {
            "label": label_of(st, legs),
            "instrument": "perp" if is_directional(st) else "options",
            "kind": ("long" if legs and legs[0].side == "buy" else "short") if is_directional(st) else ("credit" if st.entry_cash > 0 else "debit"),
            "legs": out_legs,
            "live": live,
            "greeks": self.greeks(legs) if st.status in HELD else None,
            # A capped credit is held to settlement: it has no take profit or stop to show.
            "take_profit_usd": None if tp is None or held else round(tp, 6),
            "stop_loss_usd": None if sl is None or held else round(sl, 6),
            "held_to_settlement": held,
            "hours_left": round(max(0.0, (st.expiry - time.time()) / 3600), 2),
            "expiry_label": datetime.fromtimestamp(st.expiry, UTC).strftime("%d %b %H:%M UTC"),
        }

    def _exits(self, st: Structure, legs: list[Leg], held: bool) -> dict[str, Any]:
        """The exits as prices and percentages, for the page: a perpetual's stop and target as % from
        entry and, for a strategy that trails, how far the stop has trailed and where trailing starts;
        a single option's premium at its take profit and stop."""
        entry = legs[0].entry_price if legs else None
        if not entry:
            return {}
        if is_directional(st):
            long = legs[0].side == "buy"
            pct = lambda p: None if p is None else round(100 * (p / entry - 1) * (1 if long else -1), 3)  # noqa: E731
            initial = st.initial_stop or st.stop_price
            risk = abs(entry - initial) if initial else 0.0
            moved = 0.0 if initial is None or st.stop_price is None else (st.stop_price - initial) * (1 if long else -1)
            exits: dict[str, Any] = {"stop_pct": pct(st.stop_price), "target_pct": pct(st.target_price), "initial_stop_pct": pct(initial)}
            if getattr(registry.get(st.strategy), "trails", True):
                exits["trail"] = {
                    "active": moved > 0, "initial_stop": initial, "moved": round(moved, 6),
                    "moved_r": round(moved / risk, 2) if risk else None, "best": st.peak_price,
                    "best_pct": pct(st.peak_price), "locked_in_pct": pct(st.stop_price) if moved > 0 else None,
                    "start": round(entry + (1 if long else -1) * TRAIL_START_R * risk, 2) if risk else None,
                    "rule": f"from +{TRAIL_START_R:g}R the stop is at least break-even after fees, keeps {TRAIL_LOCK:.0%} of the best gain and follows the best price {TRAIL_DISTANCE_R:g}R behind",
                }
            return exits
        if held or len(legs) != 1:
            return {}
        # One option: where its premium has to go for the take profit or the stop to fire (before fees).
        sign = 1 if legs[0].side == "buy" else -1
        return {"exit_prices": {
            "target": round(entry * (1 + sign * st.take_profit_pct / 100), 6),
            "stop": round(max(0.0, entry * (1 - sign * st.stop_loss_pct / 100)), 6),
        }}

    # -- gates ---------------------------------------------------------------------------------

    def _held(self, broker: str) -> list[Structure]:
        with session() as s:
            return list(s.exec(select(Structure).where(Structure.broker == broker, col(Structure.status).in_(HELD))).all())

    def _ready(self, broker: str, s: Settings) -> tuple[Broker, list[Structure]]:
        """The rules every entry passes first: an active, ready, unhalted broker with nothing unresolved.
        Returns the broker and what it holds."""
        if kill := kill_state():
            raise Refused(f"every entry is stopped: {kill['reason']} (resume it on the dashboard)")
        if broker not in s.active_brokers or broker not in self.brokers:
            raise Refused(f"{broker} is not an active broker")
        if why := reconcile_reason(broker):
            raise Refused(f"{broker} does not match the exchange: {why}")
        b = self.brokers[broker]
        if reason := b.not_ready():
            raise Refused(f"{broker}: {reason}")
        if halt := halt_reason(broker, s.day_timezone):
            raise Refused(f"{broker} is halted for the day: {halt}")
        held = self._held(broker)
        if stuck := [st for st in held if st.status != "open"]:
            raise Refused(f"{broker} has an unresolved structure {stuck[0].id} ({stuck[0].status}): close or resolve it first")
        return b, held

    async def gate(self, broker: str, plan: Plan, qty: int, source: str) -> tuple[Broker, dict[str, Any]]:
        """Every rule an entry must pass, the same for a click and the auto-trader. Returns the broker
        and the assessment at `qty`; raises Refused naming the first rule that fails."""
        s: Settings = self.settings()
        b, held = self._ready(broker, s)
        if not 1 <= qty <= s.max_lots:
            raise Refused(f"quantity must be 1 to {s.max_lots} lots")
        hours = (plan.expiry - time.time()) / 3600
        if hours < MIN_MANUAL_HOURS:
            raise Refused(f"{hours:.1f}h to expiry is under the {MIN_MANUAL_HOURS:g}h minimum")
        if stale := [leg.symbol for leg in plan.legs if self.feed.quote(leg.symbol) is None]:
            raise Refused(f"no fresh quote for {', '.join(stale)}")
        assessment = await self.desk.assess(plan, qty)
        if broker == "delta" and s.is_real_money and assessment["analysis"]["max_loss"] is None:
            raise Refused("no bounded loss, and the only stop is this process: not on real money")
        try:
            account = await b.account()
        except BrokerError as exc:
            raise Refused(f"{broker}: cannot read the account, so no trade ({exc})") from exc
        self._check_drawdown(broker, account.equity)
        way = direction(sum(leg_sign(leg.side) * leg.ratio * (leg.delta or 0.0) for leg in plan.legs))
        if source in AUTO_SOURCES and (why := portfolio_refusal(held, plan.underlying, unit_risk(assessment), account.equity, way, self._ways(held), plan.strategy, per_strategy(broker))):
            raise Refused(f"{broker} {why}")
        need = assessment["analysis"]["margin"] + assessment["analysis"]["entry_fees"]
        if need > account.available:
            raise Refused(f"{broker} needs {need:,.2f} of margin, {account.available:,.2f} is available")
        assessment["account"] = account.to_dict()
        return b, assessment

    # -- open ----------------------------------------------------------------------------------

    async def open(
        self, broker: str, plan: Plan, qty: int, source: str, request_id: str, decision_id: int | None = None, reason: str = "",
    ) -> dict[str, Any]:
        sid = structure_id(broker, request_id)
        async with self.lock:
            with session() as s:
                if s.get(Structure, sid) is not None:
                    return self.structure(sid)
            b, assessment = await self.gate(broker, plan, qty, source)
            credit = assessment["analysis"]["net_premium"] > 0
            st = Structure(
                id=sid, broker=broker, underlying=plan.underlying, strategy=plan.strategy, strategy_version=_version(plan.strategy),
                source=source, status="opening",
                expiry=plan.expiry, qty=qty, entry_spot=plan.spot, opened_at=time.time(), decision_id=decision_id,
                request_id=request_id, margin=assessment["analysis"]["margin"], reason=reason[:500], exit_at=plan.exit_at,
                loss_limit_usd=plan.stop_loss_usd * qty if plan.stop_loss_usd else None,
                take_profit_pct=plan.take_profit_pct if plan.take_profit_pct is not None else CREDIT_TAKE_PROFIT_PCT if credit else DEBIT_TAKE_PROFIT_PCT,
                stop_loss_pct=plan.stop_loss_pct if plan.stop_loss_pct is not None else CREDIT_STOP_LOSS_PCT if credit else DEBIT_STOP_LOSS_PCT,
            )
            legs = [
                Leg(structure_id=sid, idx=i, symbol=leg.symbol, kind=leg.kind, strike=leg.strike, side=leg.side,
                    size=leg.ratio * qty, contract_value=leg.contract_value, expiry=leg.expiry if leg.expiry != plan.expiry else None)
                for i, leg in enumerate(plan.legs)
            ]
            self._save(st)  # before its legs: they reference it
            self._save(*legs)

            error, unknown = await self._enter(b, st, legs, plan)
            if error:
                await self._abort(b, st, legs, error, unknown)
            else:
                self._opened(st, legs)
                if source in AUTO_SOURCES and st.max_loss:
                    planned = sum(-leg_sign(x.side) * x.price * x.ratio * qty * x.contract_value for x in plan.legs)
                    st.slippage_r = round((st.entry_cash - planned) / st.max_loss, 6)
                    self._save(st)
            return self.view(st, legs)

    async def _enter(self, b: Broker, st: Structure, legs: list[Leg], plan: Plan) -> tuple[str, bool]:
        """Fill every leg, bought ones first. Returns (error, outcome unknown) — ("", False) when all filled."""
        for i in sorted(range(len(legs)), key=lambda i: legs[i].side != "buy"):
            leg = legs[i]
            limit = self._limit(leg.symbol, leg.side, ENTRY_SLACK, PERP_ENTRY_SLACK, fallback=plan.legs[i].price)
            fill, error, unknown = await self._send(b, st, leg, "open", leg.side, leg.size, limit)
            if fill:
                leg.entry_price, leg.entry_fee = fill.price, fill.fee
                if fill.size < leg.size:
                    error = f"{leg.symbol} filled {fill.size} of {leg.size} contracts"
                    leg.size = fill.size  # what is actually held, so an unwind closes exactly that
                self._save(leg)
            if error:
                return error, unknown
        return "", False

    def _opened(self, st: Structure, legs: list[Leg]) -> None:
        specs = [LegSpec(leg.kind, leg.strike, leg.side, leg.size, leg.entry_price or 0.0, leg.contract_value) for leg in legs]
        a = analyze(specs, st.entry_spot or 0.0)
        st.status = "open"
        st.entry_cash = round(net_premium(specs), 6)
        st.fees = round(sum(leg.entry_fee for leg in legs), 6)
        st.max_profit, st.max_loss = a["max_profit"], a["max_loss"]
        st.margin = round(margin_required(specs, st.entry_spot or 0.0, a["max_loss"]), 6)
        self._save(st)
        track.record(st.id, st.entry_spot, -st.fees, st.opened_at)
        what = "credit" if st.entry_cash > 0 else "debit"
        self.hub.publish(
            "StructureOpened",
            f"{self._title(st)} opened on {st.broker}: {what} {abs(st.entry_cash):,.2f}, worst case "
            + (f"{st.max_loss:,.2f}" if st.max_loss is not None else "unlimited"),
            structure_id=st.id, broker=st.broker, source=st.source, strategy=st.strategy, underlying=st.underlying,
            entry_cash=st.entry_cash, max_loss=st.max_loss, max_profit=st.max_profit, qty=st.qty,
        )

    async def _abort(self, b: Broker, st: Structure, legs: list[Leg], error: str, unknown: bool) -> None:
        if unknown:
            st.status, st.error = "error", f"{error} — the order's outcome is unknown; check the exchange, then close this structure"
            self._save(st)
            self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: {st.error}", "error", structure_id=st.id, broker=st.broker)
            return
        problems = await self._exit(b, st, legs, "unwind", UNWIND_SLACK)
        if problems:
            st.status = "error"
            st.error = f"entry failed ({error}) and the unwind did not finish: {'; '.join(problems)}"
            self._save(st)
            self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: {st.error}", "error", structure_id=st.id, broker=st.broker)
            return
        self._finish(st, legs, "failed", f"entry failed: {error}")
        self.hub.publish(
            "StructureFailed", f"{self._title(st)} on {st.broker} not opened: {error}", "warning",
            structure_id=st.id, broker=st.broker, source=st.source, pnl=st.pnl,
        )

    # -- directional (the perpetual) -----------------------------------------------------------

    def perp_size(
        self, equity: float, available: float, entry: float, stop: float, contract_value: float, fee_rate: float, leverage: float,
    ) -> int:
        """Contracts whose loss at the strategy's stop, fees both ways included, is `risk_per_trade_pct`
        of equity — a wider stop buys a smaller position, never a bigger loss — and whose margin at the
        broker's `leverage` fits `TRADE_MARGIN_PCT` of what is available. With `margin_per_trade_pct` the
        target is the capital used instead: that share of equity as margin, held to a stop that costs at
        most `MARGIN_TARGET_MAX_RISK_PCT` of it."""
        s: Settings = self.settings()
        per_contract = abs(entry - stop) * contract_value + 2 * fee_rate * entry * contract_value
        if per_contract <= 0 or entry <= 0:
            return 0
        by_risk = math.floor(equity * s.risk_per_trade_pct / 100 / per_contract)
        if s.margin_per_trade_pct:
            by_risk = min(math.floor(equity * s.margin_per_trade_pct / 100 * leverage / (entry * contract_value)),
                          math.floor(equity * MARGIN_TARGET_MAX_RISK_PCT / 100 / per_contract))
        by_margin = math.floor(available * TRADE_MARGIN_PCT / 100 * leverage / (entry * contract_value))
        return max(0, min(by_risk, by_margin, s.max_lots))

    @staticmethod
    def record(strategy: str) -> dict[str, Any]:
        """What the strategy's automatic trades on every broker have measured (`edge.measure`), under
        its current `version` (a changed rule earns its own record). It sizes every automatic entry, and
        real money waits on it: paper trades count, so paper is where the edge is shown."""
        with session() as db:
            mine = db.exec(select(Structure.pnl, Structure.max_loss, Structure.margin).where(
                Structure.strategy == strategy, Structure.source != "manual", Structure.status == "closed",
                func.coalesce(Structure.strategy_version, 1) == _version(strategy),  # rows from before versions were recorded are v1
            )).all()
        return edge.measure([r for pnl, loss, margin in mine if (r := edge.r_multiple(pnl, loss or margin)) is not None])

    def vol_scale(self, underlying: str) -> tuple[float, str]:
        """`edge.vol_scale` on the underlying's daily closes from the stored year of 15m bars, worked
        out again only when a newer bar has been stored."""
        symbol = PERPETUALS[underlying]
        newest = self.feed.latest_bar_time(symbol, "15m")
        cached = self._vol.get(underlying)
        if cached is None or cached[0] != newest:
            days = resample.fold(self.feed.bars(symbol, VOL_BARS, "15m"), "15m", "1d")
            cached = self._vol[underlying] = (newest, edge.vol_scale([d["close"] for d in days]))
        return cached[1]

    @staticmethod
    def slippage_record(strategy: str) -> float | None:
        """The strategy's average fill against what it decided on, in R (`Structure.slippage_r`), over
        its current version's automatic entries."""
        with session() as db:
            rows = db.exec(select(Structure.slippage_r).where(
                Structure.strategy == strategy, col(Structure.slippage_r).is_not(None),
                func.coalesce(Structure.strategy_version, 1) == _version(strategy),
            )).all()
        return round(sum(rows) / len(rows), 4) if rows else None

    def risk_scale(self, broker: str, strategy: str, equity: float, underlying: str = "") -> tuple[float, str]:
        """The multiple of `risk_per_trade_pct` an automatic entry gets (`trading.edge`): the
        strategy's `record`, times the broker's drawdown from its equity peak, times the underlying's
        volatility (`vol_scale`), times what its latest losing days in a row allow (`streak_scale`). Returns the multiple and why it is not 1."""
        s: Settings = self.settings()
        with session() as db:
            closed = db.exec(select(Structure.pnl, Structure.closed_at).where(Structure.broker == broker, Structure.status == "closed")
                             .order_by(col(Structure.closed_at))).all()
        days: dict[str, float] = {}
        for pnl, closed_at in closed:
            if closed_at:
                day = trading_day(s.day_timezone, closed_at)
                days[day] = days.get(day, 0.0) + (pnl or 0.0)
        real = broker == "delta" and s.is_real_money
        e, why_edge = edge.scale(self.record(strategy), s.risk_per_trade_pct, real)
        d, why_dd = edge.drawdown_scale(edge.drawdown(equity, [p or 0.0 for p, _ in closed]))
        v, why_vol = self.vol_scale(underlying) if underlying else (1.0, "")
        k, why_streak = edge.streak_scale(days, trading_day(s.day_timezone), equity * s.risk_per_trade_pct / 100)
        return e * d * v * k, "; ".join(w for w in (why_edge, why_dd, why_vol, why_streak) if w)

    def _check_drawdown(self, broker: str, equity: float) -> None:
        """Equity `max_drawdown_pct` below its peak stops every entry on every broker."""
        if why := self.drawdown_breach(broker, equity):
            self.engage_kill(why)
            raise Refused(f"every entry is stopped: {why}")

    def drawdown_breach(self, broker: str, equity: float) -> str:
        s: Settings = self.settings()
        if s.max_drawdown_pct <= 0:
            return ""
        with session() as db:
            pnls = db.exec(select(Structure.pnl).where(Structure.broker == broker, Structure.status == "closed")
                           .order_by(col(Structure.closed_at))).all()
        dd = 100 * edge.drawdown(equity, [p or 0.0 for p in pnls])
        return f"{broker} equity is {dd:.1f}% below its peak (limit {s.max_drawdown_pct:g}%)" if dd >= s.max_drawdown_pct else ""

    def engage_kill(self, reason: str) -> None:
        if kill_state() is None:
            set_kill(reason)
            self.hub.publish("KillSwitch", f"every entry stopped: {reason}", "warning", reason=reason)

    async def gate_directional(
        self, broker: str, symbol: str, side: str, qty: int, stop: float, target: float, source: str = "manual", strategy: str = "",
    ) -> tuple[Broker, float, float, float]:
        """The rules a position on the perpetual passes. Returns the broker, the price, the contract
        value and the broker's leverage."""
        s: Settings = self.settings()
        b, held = self._ready(broker, s)
        # Where each strategy may hold a symbol once (`per_strategy`), an automatic entry meets only its own
        # strategy's position; a hand-made one, and every entry on Delta, meets any position on the symbol.
        by_strategy = source in AUTO_SOURCES and per_strategy(broker)
        if any(is_directional(st) and PERPETUALS[st.underlying] == symbol and not (by_strategy and st.source in AUTO_SOURCES and st.strategy != strategy) for st in held):
            raise Refused(f"{broker} already holds a {symbol} position: one per symbol")
        if not 1 <= qty <= s.max_lots:
            raise Refused(f"quantity must be 1 to {s.max_lots} contracts")
        quote = self.book(symbol)
        if quote is None:
            raise Refused(f"no fresh {symbol} price")
        price = (quote[1] if side == "buy" else quote[0]) or quote[2]
        long = side == "buy"
        if not ((stop < price < target) if long else (target < price < stop)):
            raise Refused(f"a {'long' if long else 'short'} needs its stop {'below' if long else 'above'} and its target "
                          f"{'above' if long else 'below'} the price {price:,.2f} (stop {stop:,.2f}, target {target:,.2f})")
        cv = await self.desk.contract_value(symbol)
        try:
            account = await b.account()
            leverage = await b.leverage(symbol)
        except BrokerError as exc:
            raise Refused(f"{broker}: cannot read the account, so no trade ({exc})") from exc
        self._check_drawdown(broker, account.equity)
        underlying = UNDERLYING_OF[symbol]
        way = 1 if long else -1
        if source in AUTO_SOURCES and (why := portfolio_refusal(held, underlying, abs(price - stop) * qty * cv, account.equity, way, self._ways(held), strategy, per_strategy(broker))):
            raise Refused(f"{broker} {why}")
        margin = price * qty * cv / leverage
        if margin > account.available * TRADE_MARGIN_PCT / 100:
            raise Refused(f"{qty} contracts need {margin:,.2f} of margin at {leverage:g}x, over {TRADE_MARGIN_PCT:g}% of the {account.available:,.2f} available")
        return b, price, cv, leverage

    async def open_directional(
        self, broker: str, underlying: str, side: str, qty: int, stop: float, target: float,
        strategy: str, source: str, request_id: str, reason: str = "", hold_hours: float | None = None,
        signal_price: float | None = None,
    ) -> dict[str, Any]:
        """A position on the perpetual with its strategy's own stop and target. The guard closes it
        when the mark reaches either, or after `hold_hours` (the strategy's own), else `DEFAULT_HOLD_HOURS`."""
        if underlying not in PERPETUALS:
            raise NotFound(f"unknown underlying {underlying!r}")
        if side not in ("buy", "sell"):
            raise Refused("side must be buy or sell")
        symbol = PERPETUALS[underlying]
        sid = structure_id(broker, request_id)
        async with self.lock:
            with session() as s:
                if s.get(Structure, sid) is not None:
                    return self.structure(sid)
            b, price, cv, leverage = await self.gate_directional(broker, symbol, side, qty, stop, target, source, strategy)
            now = time.time()
            st = Structure(
                id=sid, broker=broker, underlying=underlying, strategy=strategy, strategy_version=_version(strategy),
                source=source, status="opening",
                expiry=now + (hold_hours or DEFAULT_HOLD_HOURS) * 3600, qty=qty, entry_spot=price, opened_at=now, request_id=request_id,
                stop_price=stop, target_price=target, reason=reason[:500], take_profit_pct=0.0, stop_loss_pct=0.0,
                initial_stop=stop, peak_price=price,
                margin=round(price * qty * cv / leverage, 6),
            )
            leg = Leg(structure_id=sid, idx=0, symbol=symbol, kind="perp", strike=0.0, side=side, size=qty, contract_value=cv)
            self._save(st)
            self._save(leg)
            limit = self._limit(symbol, side, ENTRY_SLACK, PERP_ENTRY_SLACK)
            fill, error, unknown = await self._send(b, st, leg, "open", side, qty, limit or price)
            if fill:
                leg.entry_price, leg.entry_fee, leg.size = fill.price, fill.fee, fill.size
                self._save(leg)
                self._opened_directional(st, leg, leverage)
                if signal_price and fill.price != stop:
                    st.slippage_r = round((1 if side == "buy" else -1) * (signal_price - fill.price) / abs(fill.price - stop), 6)
                    self._save(st)
                await self._protect(b, st, leg)
            elif unknown:
                st.status, st.error = "error", f"{error} — the order's outcome is unknown; check the exchange, then close this position"
                self._save(st)
                self.hub.publish("StructureError", f"{self._title(st)} on {broker}: {st.error}", "error", structure_id=st.id, broker=broker)
            else:
                self._finish(st, [leg], "failed", f"entry failed: {error}")
                self.hub.publish("StructureFailed", f"{self._title(st)} on {broker} not opened: {error}", "warning",
                                 structure_id=st.id, broker=broker, source=source, pnl=st.pnl)
            return self.structure(sid)  # read back: a refused exchange stop has closed it since

    def _opened_directional(self, st: Structure, leg: Leg, leverage: float) -> None:
        units = leg.size * leg.contract_value
        entry = leg.entry_price or 0.0
        exit_fee = leg.entry_fee  # the close pays about what the entry did
        st.status = "open"
        st.qty = leg.size
        st.entry_spot = entry
        st.entry_cash = round(-leg_sign(leg.side) * entry * units, 6)
        st.fees = round(leg.entry_fee, 6)
        st.max_loss = round(abs(entry - (st.stop_price or entry)) * units + leg.entry_fee + exit_fee, 6)
        st.max_profit = round(abs((st.target_price or entry) - entry) * units - leg.entry_fee - exit_fee, 6)
        st.margin = round(entry * units / leverage, 6)
        self._save(st)
        track.record(st.id, entry, -st.fees, st.opened_at)
        self.hub.publish(
            "StructureOpened",
            f"{self._title(st)} opened on {st.broker} at {entry:,.2f}: stop {st.stop_price:,.2f}, target {st.target_price:,.2f}",
            structure_id=st.id, broker=st.broker, source=st.source, strategy=st.strategy, underlying=st.underlying,
            max_loss=st.max_loss, max_profit=st.max_profit, qty=st.qty,
        )

    # -- close ---------------------------------------------------------------------------------

    async def _protect(self, b: Broker, st: Structure, leg: Leg) -> None:
        """Leave the strategy's stop with the exchange, so the position is protected when this process
        is not. A broker that will not hold it gets the position closed now: open without a stop on
        the exchange that offers one is not a state to sit in."""
        order = LegOrder(stop_cid(st), leg.symbol, "sell" if leg.side == "buy" else "buy", leg.size,
                         st.stop_price or 0.0, leg.contract_value, reduce_only=True)
        try:
            st.stop_order_id = await b.protect(order.symbol, order.side, order.size, order.limit_price, order.client_order_id)
        except (BrokerError, BrokerTimeout) as exc:
            self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: the exchange stop was not placed ({exc}); closing it",
                             "error", structure_id=st.id, broker=st.broker)
            await self._close(st.id, f"closed: the exchange stop could not be placed ({exc})")
            return
        if st.stop_order_id:
            self._record(order, st, "stop")
            self._save(st)

    async def trail(self, st: Structure, legs: list[Leg]) -> None:
        """Move a perpetual position's stop up behind the best mark (`TRAIL_*`). On a broker that holds
        the stop on the exchange, the tighter stop is placed BEFORE the old one is cancelled, so the
        position is never without one; if the new one is refused the old, wider one stays."""
        leg = legs[0] if legs else None
        quote = self.book(leg.symbol) if leg else None
        if leg is None or quote is None or leg.entry_price is None or st.status != "open":
            return
        if not getattr(registry.get(st.strategy), "trails", True):
            return  # this strategy holds its own stop (`Strategy.trails`)
        long, mark, entry = leg.side == "buy", quote[2], leg.entry_price
        initial = st.initial_stop or st.stop_price
        risk = abs(entry - (initial or entry))
        if not initial or risk <= 0 or st.stop_price is None:
            return
        peak = max(st.peak_price or entry, mark) if long else min(st.peak_price or entry, mark)
        if peak != st.peak_price or st.initial_stop is None:
            st.peak_price, st.initial_stop = peak, initial
            self._save(st)
        if (peak - entry if long else entry - peak) < TRAIL_START_R * risk:
            return
        even = entry * (1 + (1 if long else -1) * (2 * self.desk.cached_fee(leg.symbol).taker + TRAIL_SLIPPAGE))  # break-even after fees both ways and the stop's own slippage
        locked = even + TRAIL_LOCK * (peak - even)
        wanted = max(peak - TRAIL_DISTANCE_R * risk, even, locked) if long else min(peak + TRAIL_DISTANCE_R * risk, even, locked)
        if (wanted - st.stop_price if long else st.stop_price - wanted) < TRAIL_STEP_R * risk:
            return
        async with self.lock:
            fresh = self._load(st.id)[0]
            if fresh.status != "open" or fresh.stop_price != st.stop_price:
                return  # closed, or moved, since it was read: the next check starts from what is there
            st = fresh
            b = self.brokers[st.broker]
            if st.stop_order_id:
                if await b.lookup(stop_cid(st)) is not None:
                    return  # the old stop just filled: the guard books it, nothing moves now
                old_id, old_cid = st.stop_order_id, stop_cid(st)
                st.stop_moves += 1
                order = LegOrder(stop_cid(st), leg.symbol, "sell" if long else "buy", leg.size, wanted, leg.contract_value, reduce_only=True)
                try:
                    st.stop_order_id = await b.protect(order.symbol, order.side, order.size, wanted, order.client_order_id)
                except (BrokerError, BrokerTimeout) as exc:
                    st.stop_moves -= 1
                    log.warning("trail_not_placed structure=%s stop=%.2f error=%s", st.id, wanted, exc)
                    return  # the old, wider stop is still with the exchange
                self._record(order, st, "stop")
                try:
                    await b.unprotect(leg.symbol, old_id)
                    self._mark_order(old_cid, status="cancelled")
                except (BrokerError, BrokerTimeout) as exc:
                    log.warning("trail_old_stop_not_cancelled structure=%s order=%s error=%s", st.id, old_id, exc)
            moved_from, st.stop_price = st.stop_price, round(wanted, 6)
            self._save(st)
        self.hub.publish("StopTrailed", f"{self._title(st)} on {st.broker}: stop {moved_from:,.2f} -> {st.stop_price:,.2f} (best {peak:,.2f})",
                         structure_id=st.id, broker=st.broker)

    async def stop_filled(self, st: Structure) -> bool:
        """Has the stop the exchange holds for `st` filled? False when there is none or it cannot be read."""
        if not st.stop_order_id:
            return False
        try:
            return await self.brokers[st.broker].lookup(stop_cid(st)) is not None
        except (BrokerError, BrokerTimeout):
            return False

    async def _stopped_out(self, b: Broker, st: Structure, legs: list[Leg]) -> bool:
        """Before closing a position whose stop the exchange holds: book the stop if it filled, else
        cancel it so it cannot later act on another position. True when the position is accounted for."""
        try:
            fill = await b.lookup(stop_cid(st))
            if fill is None:
                await b.unprotect(legs[0].symbol, st.stop_order_id)
                self._mark_order(stop_cid(st), status="cancelled")
                st.stop_order_id = ""
                self._save(st)
                return False
        except (BrokerError, BrokerTimeout) as exc:
            fill = await b.lookup(stop_cid(st))  # a cancel that fails is most often a stop that just filled
            if fill is None:
                self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: its exchange stop could not be cancelled ({exc}); check the exchange",
                                 "error", structure_id=st.id, broker=st.broker)
                return False
        leg = legs[0]
        self._mark_order(stop_cid(st), fill=fill)
        if fill.size < leg.size:
            st.status, st.error = "error", f"the exchange stop filled {fill.size} of {leg.size} contracts; check the exchange, then close this position"
            self._save(st)
            return True
        leg.exit_price, leg.exit_fee = fill.price, fill.fee
        self._save(leg)
        st.stop_order_id = ""
        self._finish(st, legs, "closed", f"stop loss: the exchange stop filled at {fill.price:,.2f}")
        self._closed_event(st)
        return True

    async def close(self, sid: str, reason: str = "closed from the dashboard") -> dict[str, Any]:
        async with self.lock:
            return await self._close(sid, reason)

    async def _close(self, sid: str, reason: str) -> dict[str, Any]:
        st, legs = self._load(sid)
        if st.status not in ("open", "error"):
            raise Refused(f"structure {sid} is {st.status}, not open")
        b = self.brokers[st.broker]
        await self._resolve_unknown(b, st, legs)
        if st.stop_order_id and await self._stopped_out(b, st, legs):
            return self.view(st, legs)
        st.status = "closing"
        self._save(st)
        problems = await self._exit(b, st, legs, "close", CLOSE_SLACK)
        if problems:
            st.status, st.error = "error", "close did not finish: " + "; ".join(problems)
            self._save(st)
            self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: {st.error}", "error", structure_id=st.id, broker=st.broker)
        else:
            self._finish(st, legs, "closed", reason)
            self._closed_event(st)
        return self.view(st, legs)

    async def adjust(self, sid: str, adj: Adjustment) -> dict[str, Any]:
        """Roll part of an open structure: close the legs `adj` names (sold ones bought back, reduce-only), then open
        its replacements. A close that fails changes nothing. A replacement that fails leaves the structure with fewer
        shorts than it had, never more, and the strategy — which reads the legs — finishes the roll on a later check.
        An order whose outcome is unknown makes the structure `error`, as on entry: nothing is resent, the guard gets
        it flat. The gate is not run again: the structure is already held, and a roll only moves a short further out."""
        async with self.lock:
            st, legs = self._load(sid)
            if st.status != "open":
                raise Refused(f"structure {sid} is {st.status}, not open")
            b = self.brokers[st.broker]
            await self._resolve_unknown(b, st, legs)
            closing = [leg for leg in legs if leg.idx in adj.close]
            if closing and (problems := await self._exit(b, st, closing, "adjust", CLOSE_SLACK)):
                st.error = "adjustment not completed: " + "; ".join(problems)
                self._save(st)
                self.hub.publish("StructureAdjustFailed", f"{self._title(st)} on {st.broker}: {st.error}", "warning", structure_id=st.id, broker=st.broker)
                return self.view(st, self._load(sid)[1])
            if adj.open:
                first = max((leg.idx for leg in legs), default=-1) + 1
                new = [
                    Leg(structure_id=sid, idx=first + i, symbol=pl.symbol, kind=pl.kind, strike=pl.strike, side=pl.side, size=pl.ratio * st.qty,
                        contract_value=pl.contract_value, expiry=pl.expiry if pl.expiry != st.expiry else None)
                    for i, pl in enumerate(adj.open)
                ]
                self._save(*new)
                plan = Plan(strategy=st.strategy, underlying=st.underlying, expiry=st.expiry, spot=self.feed.spot(st.underlying) or 0.0, legs=adj.open)
                error, unknown = await self._enter(b, st, new, plan)
                if error:
                    if unknown:
                        st.status, st.error = "error", f"{error} — the order's outcome is unknown; check the exchange, then close this structure"
                        self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: {st.error}", "error", structure_id=st.id, broker=st.broker)
                    else:
                        st.error = f"adjustment not completed: {error}"
                        with session() as s:  # an unfilled replacement is no leg: the retry makes a fresh one
                            for leg in new:
                                if leg.entry_price is None:
                                    s.delete(s.get(Leg, leg.id))
                            s.commit()
                        self.hub.publish("StructureAdjustFailed", f"{self._title(st)} on {st.broker}: {st.error}", "warning", structure_id=st.id, broker=st.broker)
                    self._save(st)
                    return self.view(st, self._load(sid)[1])
            st.adjustments, st.error = st.adjustments + 1, ""
            self._save(st)
            self.hub.publish("StructureAdjusted", f"{self._title(st)} on {st.broker} adjusted: {adj.reason}", structure_id=st.id, broker=st.broker, reason=adj.reason)
            return self.view(st, self._load(sid)[1])

    async def settle_expired(self, sid: str) -> dict[str, Any]:
        """Legs still held past expiry, settled at intrinsic value on the index. A leg of a later expiry (a
        structure whose legs expire on different days) has not expired: it is closed at the market instead."""
        async with self.lock:
            st, legs = self._load(sid)
            if st.status not in ("open", "error"):
                raise Refused(f"structure {sid} is {st.status}, not open")
            spot = self._settlement_price(st)
            if spot is None:
                raise Refused(f"no {st.underlying} price at expiry to settle {sid} at")
            b = self.brokers[st.broker]
            for leg in legs:
                if leg.entry_price is None or leg.exit_price is not None or (leg.expiry or st.expiry) > st.expiry:
                    continue
                order = LegOrder(f"{st.id}{leg.idx}x", leg.symbol, "sell" if leg.side == "buy" else "buy", leg.size, 0.0, leg.contract_value)
                price = intrinsic(leg.kind, leg.strike, spot)
                self._record(order, st, "settle")
                fill = await b.settle(order, price)
                self._mark_order(order.client_order_id, fill=fill)
                leg.exit_price, leg.exit_fee = fill.price, fill.fee
                self._save(leg)
            later = any(leg.entry_price is not None and leg.exit_price is None for leg in legs)  # the later-dated legs
            if later and (problems := await self._exit(b, st, legs, "close", CLOSE_SLACK)):
                st.status, st.error = "error", "the legs of a later expiry did not close: " + "; ".join(problems)
                self._save(st)
                self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: {st.error}", "error", structure_id=st.id, broker=st.broker)
                return self.view(st, legs)
            self._finish(st, legs, "closed", f"settled at expiry on index {spot:,.2f}")
            self._closed_event(st)
            return self.view(st, legs)

    def _settlement_price(self, st: Structure) -> float | None:
        """The index the structure expired on. Settled late — the engine was down at expiry — today's
        price is not it: the stored 1m close of the perpetual at expiry is, and until that bar has
        been backfilled there is nothing to settle at."""
        if time.time() - st.expiry <= SETTLE_LIVE_SECONDS:
            return self.feed.spot(st.underlying)
        with session() as s:
            bar = s.exec(
                select(Bar).where(Bar.symbol == PERPETUALS[st.underlying], Bar.interval == "1m",
                                  col(Bar.time) <= st.expiry - 60, col(Bar.time) >= st.expiry - 600)
                .order_by(col(Bar.time).desc()).limit(1)
            ).first()
        return bar.close if bar else None

    async def close_all(self, reason: str, broker: str = "") -> dict[str, Any]:
        """The kill switch: every open structure, on one broker or all of them."""
        closed, errors = [], []
        for name in [broker] if broker else list(self.brokers):
            for st in self._held(name):
                if st.status not in ("open", "error"):
                    continue
                try:
                    view = await self.close(st.id, reason)
                except Exception as exc:
                    errors.append(f"{st.id}: {exc}")
                    continue
                if view["status"] == "closed":
                    closed.append(st.id)
                else:
                    errors.append(f"{st.id}: {view['error']}")
        return {"closed": closed, "errors": errors}

    async def open_test_set(self) -> list[dict[str, Any]]:
        """Paper only: everything that may be held at once — per underlying one option structure and
        one perpetual position (sell and buy alternate, so both are seen) —
        each at the smallest size and through the same gates as any entry. A slot already taken is
        reported as refused, never forced."""
        broker, stamp = "paper", time.time_ns()
        out: list[dict[str, Any]] = []

        async def attempt(underlying: str, kind: str, opening: Any) -> None:
            row: dict[str, Any] = {"underlying": underlying, "kind": kind}
            try:
                view = await opening()
                row |= {"label": view["label"], "status": view["status"], "error": view["error"]}
            except (Refused, NotFound, BrokerError) as exc:
                row["refused"] = str(exc)
            out.append(row)

        for i, underlying in enumerate(PERPETUALS):
            async def structure(u: str = underlying) -> dict[str, Any]:
                if any(st.underlying == u and not is_directional(st) for st in self._held(broker)):
                    raise Refused(f"{broker} already holds a {u} option structure")
                plan = self.desk.plan(u, "iron_condor")
                return await self.open(broker, plan, 1, "manual", f"test-{u}-options-{stamp}")

            async def perp(u: str = underlying, side: str = "buy" if i % 2 else "sell") -> dict[str, Any]:
                quote = self.book(PERPETUALS[u])
                if quote is None:
                    raise Refused(f"no fresh {PERPETUALS[u]} price")
                price, away = quote[2], 1 if side == "buy" else -1
                return await self.open_directional(
                    broker, u, side, 1, price * (1 - 0.02 * away), price * (1 + 0.04 * away),
                    "manual", "manual", f"test-{u}-perp-{stamp}", "test position from Settings",
                )

            await attempt(underlying, "options", structure)
            await attempt(underlying, "perpetual", perp)
        return out

    async def update_exits(self, sid: str, take_profit_pct: float, stop_loss_pct: float) -> dict[str, Any]:
        if not ((take_profit_pct == 0 or 5 <= take_profit_pct <= 1000) and 5 <= stop_loss_pct <= 500):
            raise Refused("take profit must be 0 (none) or 5-1000% and stop loss 5-500%")
        async with self.lock:  # the guard writes the same row
            st, legs = self._load(sid)
            if st.status not in ("open", "error"):
                raise Refused(f"structure {sid} is {st.status}")
            st.take_profit_pct, st.stop_loss_pct = take_profit_pct, stop_loss_pct
            self._save(st)
            return self.view(st, legs)

    def recover(self) -> list[str]:
        """At start: a structure the last process left `opening` or `closing` was interrupted mid-way.
        Fills it recorded are put on their legs, orders it sent and never heard back from are marked
        unknown, and it goes to `error` — so the guard looks the orders up and gets it flat, and the
        broker takes no new entry until then. Returns the ids it recovered."""
        out = []
        with session() as s:
            stuck = list(s.exec(select(Structure).where(col(Structure.status).in_(("opening", "closing")))).all())
        for st in stuck:
            legs = self._load(st.id)[1]
            with session() as s:
                records = list(s.exec(select(OrderRecord).where(OrderRecord.structure_id == st.id)).all())
            for rec in records:
                if rec.purpose not in ("open", "close", "unwind"):
                    continue
                idx = rec.client_order_id[len(st.id): len(st.id) + 1]
                leg = next((leg for leg in legs if str(leg.idx) == idx and leg.symbol == rec.symbol), None)
                if rec.status == "pending":
                    self._mark_order(rec.client_order_id, status="unknown", error="interrupted by a restart")
                elif rec.status == "filled" and leg is not None and rec.fill_price is not None:
                    if rec.purpose == "open" and leg.entry_price is None:
                        leg.entry_price, leg.entry_fee, leg.size = rec.fill_price, rec.fee, rec.filled_size or leg.size
                    elif rec.purpose != "open" and leg.entry_price is not None and leg.exit_price is None:
                        leg.exit_price, leg.exit_fee = rec.fill_price, rec.fee
                    self._save(leg)
            was = st.status
            st.status = "error"
            st.error = f"interrupted by a restart while {was}: its orders are being looked up and it will be closed"
            self._save(st)
            self.hub.publish("StructureError", f"{self._title(st)} on {st.broker}: {st.error}", "error", structure_id=st.id, broker=st.broker)
            out.append(st.id)
        return out

    async def _exit(self, b: Broker, st: Structure, legs: list[Leg], purpose: str, slack: float) -> list[str]:
        """Exit every held leg, sold ones first. A short that cannot be bought back stops the rest:
        selling its protection after that would leave it naked. Returns what did not exit."""
        problems: list[str] = []
        held = [leg for leg in legs if leg.entry_price is not None and leg.exit_price is None]
        for leg in sorted(held, key=lambda leg: leg.side != "sell"):
            side = "buy" if leg.side == "sell" else "sell"
            limit = self._limit(leg.symbol, side, slack, PERP_CLOSE_SLACK)
            if limit is None:
                problems.append(f"{leg.symbol}: no fresh quote to {side} at")
                if leg.side == "sell":
                    break
                continue
            fill, error, _unknown = await self._send(b, st, leg, purpose, side, leg.size, limit, reduce_only=True)
            if fill and fill.size == leg.size:
                leg.exit_price, leg.exit_fee = fill.price, fill.fee
                self._save(leg)
                continue
            if fill:  # partly exited: the exited part becomes its own leg, the rest stays held
                done = Leg(structure_id=st.id, idx=leg.idx, symbol=leg.symbol, kind=leg.kind, strike=leg.strike, side=leg.side,
                           size=fill.size, contract_value=leg.contract_value, entry_price=leg.entry_price,
                           entry_fee=leg.entry_fee * fill.size / leg.size, exit_price=fill.price, exit_fee=fill.fee)
                leg.entry_fee -= done.entry_fee
                leg.size -= fill.size
                self._save(leg, done)
                legs.append(done)
                error = error or f"{leg.symbol}: {leg.size} contracts did not exit"
            problems.append(error)
            if leg.side == "sell":
                break
        return problems

    def _limit(self, symbol: str, side: str, slack: float, perp_slack: float, fallback: float | None = None) -> float | None:
        """The worst price an order accepts: the touch it trades against, plus slack — a perpetual's
        own, much tighter one. None when there is nothing fresh to price it from."""
        quote = self.book(symbol)
        ref = ((quote[1] if side == "buy" else quote[0]) or quote[2]) if quote else None
        ref = ref or fallback
        if not ref:
            return None
        k = perp_slack if is_perp(symbol) else slack
        return ref * (1 + k) if side == "buy" else ref * (1 - k)

    async def _resolve_unknown(self, b: Broker, st: Structure, legs: list[Leg]) -> None:
        """Before closing a structure in error, settle what its unknown orders actually did."""
        with session() as s:
            unknown = s.exec(select(OrderRecord).where(OrderRecord.structure_id == st.id, OrderRecord.status == "unknown")).all()
        for rec in unknown:
            try:
                fill = await b.lookup(rec.client_order_id)
            except BrokerTimeout as exc:
                raise Refused(f"{rec.client_order_id} still cannot be looked up: {exc}") from exc
            self._mark_order(rec.client_order_id, fill=fill, error="" if fill else "not filled (looked up)")
            leg = next((leg for leg in legs if leg.symbol == rec.symbol), None)
            if fill and leg is not None:
                if rec.purpose == "open" and leg.entry_price is None:
                    leg.entry_price, leg.entry_fee, leg.size = fill.price, fill.fee, fill.size
                elif rec.purpose != "open" and leg.exit_price is None:
                    leg.exit_price, leg.exit_fee = fill.price, fill.fee
                self._save(leg)

    # -- orders --------------------------------------------------------------------------------

    async def _send(
        self, b: Broker, st: Structure, leg: Leg, purpose: str, side: str, size: int, limit: float, reduce_only: bool = False,
    ) -> tuple[Fill | None, str, bool]:
        """One leg order. Returns (fill, error, outcome unknown)."""
        with session() as s:
            attempt = len(s.exec(select(OrderRecord).where(OrderRecord.structure_id == st.id, OrderRecord.symbol == leg.symbol, OrderRecord.purpose == purpose)).all())
        order = LegOrder(f"{st.id}{leg.idx}{purpose[0]}{attempt}", leg.symbol, side, size, limit, leg.contract_value, reduce_only)
        self._record(order, st, purpose)
        try:
            fill = await b.execute(order)
        except BrokerTimeout as exc:
            fill, known = await self._look_up(b, order.client_order_id)
            if not known:
                self._mark_order(order.client_order_id, status="unknown", error=str(exc))
                return None, f"{leg.symbol} {side}: {exc}", True
            if fill is None:
                self._mark_order(order.client_order_id, error=f"timed out, then found unfilled: {exc}")
                return None, f"{leg.symbol} {side}: not filled", False
        except BrokerError as exc:
            self._mark_order(order.client_order_id, error=str(exc))
            return None, f"{leg.symbol} {side}: {exc}", False
        self._mark_order(order.client_order_id, fill=fill)
        return fill, "", False

    @staticmethod
    async def _look_up(b: Broker, cid: str) -> tuple[Fill | None, bool]:
        for delay in RESOLVE_DELAYS:
            await asyncio.sleep(delay)
            try:
                return await b.lookup(cid), True
            except BrokerTimeout:
                continue
        return None, False

    @staticmethod
    def _record(order: LegOrder, st: Structure, purpose: str) -> None:
        now = time.time()
        with session() as s:
            s.add(OrderRecord(
                client_order_id=order.client_order_id, structure_id=st.id, broker=st.broker, purpose=purpose, symbol=order.symbol,
                side=order.side, size=order.size, limit_price=round(order.limit_price, 6), status="pending", created_at=now, updated_at=now,
            ))
            s.commit()

    @staticmethod
    def _mark_order(cid: str, fill: Fill | None = None, status: str = "", error: str = "") -> None:
        with session() as s:
            rec = s.get(OrderRecord, cid)
            if rec is None:
                return
            if fill is not None:
                rec.status, rec.fill_price, rec.filled_size, rec.fee, rec.exchange_id = "filled", fill.price, fill.size, fill.fee, fill.exchange_id
            else:
                rec.status = status or "failed"
            rec.error, rec.updated_at = error[:500], time.time()
            s.add(rec)
            s.commit()

    # -- bookkeeping ---------------------------------------------------------------------------

    def _finish(self, st: Structure, legs: list[Leg], status: str, reason: str) -> None:
        entered = [leg for leg in legs if leg.entry_price is not None]
        st.entry_cash = round(sum(-leg_sign(leg.side) * (leg.entry_price or 0) * leg.size * leg.contract_value for leg in entered), 6)
        st.exit_cash = round(sum(leg_sign(leg.side) * (leg.exit_price or 0) * leg.size * leg.contract_value for leg in entered), 6)
        st.fees = round(sum(leg.entry_fee + leg.exit_fee for leg in entered), 6)
        st.pnl = round(st.entry_cash + st.exit_cash - st.fees, 6)
        st.status, st.close_reason, st.error = status, reason, ""
        st.closed_at = time.time()
        st.exit_spot = self.feed.spot(st.underlying)
        st.mark_pnl = None
        self._save(st)
        if status == "closed":  # the track ends at the fill that closed it, with the P&L it booked
            track.record(st.id, entered[0].exit_price if is_directional(st) and entered else st.exit_spot, st.pnl, st.closed_at)

    def _closed_event(self, st: Structure) -> None:
        self.hub.publish(
            "StructureClosed", f"{self._title(st)} closed on {st.broker}: {st.pnl:+,.2f} — {st.close_reason}",
            "info", structure_id=st.id, broker=st.broker, source=st.source, strategy=st.strategy, pnl=st.pnl, reason=st.close_reason,
        )

    @staticmethod
    def _title(st: Structure) -> str:
        if is_directional(st):
            return f"{label_of(st)} {'long' if st.entry_cash < 0 else 'short'} {PERPETUALS[st.underlying]} ×{st.qty}"
        day = datetime.fromtimestamp(st.expiry, UTC).strftime("%d %b")
        return f"{label_of(st)} {st.underlying} {day} ×{st.qty}"

    @staticmethod
    def _save(*objs: Any) -> None:
        with session() as s:
            for obj in objs:
                s.add(obj)
            s.commit()
            for obj in objs:
                s.refresh(obj)

    # -- results -------------------------------------------------------------------------------

    def stats(self, broker: str = "") -> dict[str, Any]:
        tz = self.settings().day_timezone
        with session() as s:
            q = select(Structure).where(Structure.status == "closed")
            if broker:
                q = q.where(Structure.broker == broker)
            rows = list(s.exec(q.order_by(Structure.closed_at)).all())

        def summary(trades: list[Structure]) -> dict[str, Any]:
            pnls = [t.pnl or 0.0 for t in trades]
            rs = [r for t in trades if (r := edge.r_multiple(t.pnl, t.max_loss or t.margin)) is not None]
            gross = [t.entry_cash + t.exit_cash for t in trades]
            fees = [t.fees for t in trades]
            wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
            n = len(pnls)
            run = peak = drawdown = 0.0
            days: dict[str, float] = {}
            for t in trades:  # in close order, as `rows` is
                run += t.pnl or 0.0
                peak = max(peak, run)
                drawdown = max(drawdown, peak - run)
                day = trading_day(tz, t.closed_at)
                days[day] = days.get(day, 0.0) + (t.pnl or 0.0)
            return {
                "trades": n, "wins": len(wins), "losses": len(losses),
                "win_rate": round(100 * len(wins) / n, 1) if n else None,
                "pnl": round(sum(pnls), 4),
                "gross_pnl": round(sum(gross), 4),
                "fees": round(sum(fees), 4),
                "avg_win": round(sum(wins) / len(wins), 4) if wins else None,
                "avg_loss": round(sum(losses) / len(losses), 4) if losses else None,
                "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
                "expectancy": round(sum(pnls) / n, 4) if n else None,
                "best": round(max(pnls), 4) if pnls else None, "worst": round(min(pnls), 4) if pnls else None,
                "avg_hold_hours": round(sum((t.closed_at or 0) - t.opened_at for t in trades) / n / 3600, 2) if n else None,
                "max_drawdown": round(drawdown, 4),
            } | ratios(list(days.values())) | edge.measure(rs)

        curve, total = [], 0.0
        daily: dict[str, float] = {}
        for t in rows:
            total += t.pnl or 0.0
            curve.append({"ts": t.closed_at, "pnl": round(total, 4), "trade": round(t.pnl or 0.0, 4), "strategy": t.strategy, "id": t.id})
            day = trading_day(tz, t.closed_at)
            daily[day] = round(daily.get(day, 0.0) + (t.pnl or 0.0), 4)

        # Cut by strategy, symbol, side or time on the Analysis page, from the trades themselves.
        return {
            "overall": summary(rows),
            "curve": curve,
            "daily": daily,
        }
