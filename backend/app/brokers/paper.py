"""The simulated broker. It fills where the real book would: a purchase at the ask, a sale at the bid
(the mark plus slippage only when that side is empty), refuses a fill beyond the order's limit, and
charges the fee the exchange's product spec states. Its cash lives in SQLite, so it survives
restarts; equity is that cash plus every open leg marked at its live quote.

A perpetual held through a funding settlement pays (or receives) funding as on the exchange
(`charge_funding`): without it a position held for days looks better on paper than it is.
"""

from __future__ import annotations

import math
import time
from collections.abc import Awaitable, Callable

from sqlmodel import col, delete, select

from app.brokers.base import Account, Fill, LegOrder
from app.core.db import kv_get, kv_set, session
from app.core.models import Leg, OrderRecord, PaperAccount, Structure, TradeCandle
from app.errors import BrokerError, Refused
from app.market.feed import MarketFeed
from app.market.options import OPTION_SLIPPAGE, PERP_SLIPPAGE, UNDERLYING_OF
from app.options.assess import FeeRate, leg_fee
from app.settings import Settings

HELD = ("opening", "open", "closing", "error")
FUNDING_SECONDS = 8 * 3600  # Delta settles perpetual funding at 00:00, 08:00 and 16:00 UTC
FUNDING_KEY = "paper:funding_at"  # the last settlement charged


class PaperBroker:
    name = "paper"

    def __init__(self, feed: MarketFeed, settings: Callable[[], Settings], fee_rate: Callable[[str], Awaitable[FeeRate]]) -> None:
        self.feed = feed
        self.settings = settings
        self.fee_rate = fee_rate

    def not_ready(self) -> str:
        return ""

    def _row(self) -> PaperAccount:
        with session() as s:
            row = s.get(PaperAccount, 1)
            if row is None:
                balance = self.settings().paper_starting_balance
                row = PaperAccount(id=1, cash=balance, starting_balance=balance, created_at=time.time())
                s.add(row)
                s.commit()
            return row

    async def account(self) -> Account:
        acct = self._row()
        with session() as s:
            structures = s.exec(select(Structure).where(Structure.broker == self.name, col(Structure.status).in_(HELD))).all()
            ids = [st.id for st in structures]
            legs = s.exec(select(Leg).where(col(Leg.structure_id).in_(ids))).all() if ids else []
        value, notional, stale = 0.0, 0.0, []
        for leg in legs:
            if leg.entry_price is None or leg.exit_price is not None:
                continue
            touch = self._touch(leg.symbol)
            sign = 1 if leg.side == "buy" else -1
            if touch is None:
                stale.append(leg.symbol)
                price = leg.entry_price
            else:  # what closing would get: a long sold at the bid, a short bought back at the ask
                bid, ask, mark, _, slip = touch
                price = (bid or mark * (1 - slip)) if sign > 0 else (ask or mark * (1 + slip))
            value += sign * price * leg.size * leg.contract_value
            if leg.kind == "perp":  # its notional is not spent cash: shown back in the wallet
                notional += sign * leg.entry_price * leg.size * leg.contract_value
        margin = sum(st.margin for st in structures)
        equity = acct.cash + value
        return Account(
            broker=self.name, currency="USD", equity=round(equity, 6), available=round(equity - margin, 6),
            margin_used=round(margin, 6), cash=round(acct.cash + notional, 6),
            extra={"starting_balance": acct.starting_balance, "fees_paid": round(acct.fees_paid, 6), "created_at": acct.created_at, "unpriced_legs": stale},
        )

    async def leverage(self, symbol: str) -> float:
        return self.settings().paper_leverage

    def _touch(self, symbol: str) -> tuple[float | None, float | None, float, float, float] | None:
        """(bid, ask, mark, the spot fees are charged on, slippage) for an option or a perpetual."""
        if symbol in UNDERLYING_OF:
            perp = self.feed.perp(UNDERLYING_OF[symbol])
            if perp is None:
                return None
            return perp.stats.get("bid") or None, perp.stats.get("ask") or None, perp.mark, perp.mark, PERP_SLIPPAGE
        q = self.feed.quote(symbol)
        if q is None or not q.mark:
            return None
        return q.bid, q.ask, q.mark, q.spot or self.feed.spot(q.underlying) or 0.0, OPTION_SLIPPAGE

    async def execute(self, order: LegOrder) -> Fill:
        touch = self._touch(order.symbol)
        if touch is None:
            raise BrokerError(f"paper: no fresh quote for {order.symbol}")
        bid, ask, mark, spot, slip = touch
        if order.side == "buy":
            price = ask or mark * (1 + slip)
            beyond = price > order.limit_price
        else:
            price = bid or mark * (1 - slip)
            beyond = price < order.limit_price
        if beyond:
            raise BrokerError(f"paper: {order.symbol} would {order.side} at {price:,.2f}, beyond the limit {order.limit_price:,.2f}")
        # An IOC fills what the touch shows and no more: the rest of the book is worse than the limit.
        size = order.size
        if (shown := self._shown(order.symbol, order.side)) is not None:
            size = min(size, int(shown))
            if size < 1:
                raise BrokerError(f"paper: nothing shown on the {'ask' if order.side == 'buy' else 'bid'} of {order.symbol}")
        units = size * order.contract_value
        fee = leg_fee(price, units, spot, await self.fee_rate(order.symbol))
        # An option's premium changes hands; a perpetual's notional does too, here, and comes back on
        # the close — the same arithmetic, so equity = cash + every held leg at its mark either way.
        cash = (price if order.side == "sell" else -price) * units - fee
        return self._book(order, price, fee, cash, size)

    async def settle(self, order: LegOrder, price: float) -> Fill:
        cash = (price if order.side == "sell" else -price) * order.size * order.contract_value
        return self._book(order, price, 0.0, cash)

    async def protect(self, symbol: str, side: str, size: int, stop_price: float, client_order_id: str) -> str:
        return ""  # the simulated book lives in this process: the guard is its stop

    async def unprotect(self, symbol: str, order_id: str) -> None:
        return None

    async def charge_funding(self, now: float | None = None) -> str:
        """Funding on every open paper perpetual for each settlement since the last one charged, at
        the live rate on the live mark: a long pays a positive rate, a short receives it. A position
        opened after a settlement does not pay it. Booked into the leg's entry fee, so the cash, the
        structure's P&L and its valuation all carry it."""
        now = time.time() if now is None else now
        due = math.floor(now / FUNDING_SECONDS) * FUNDING_SECONDS
        last = kv_get(FUNDING_KEY)
        if last is None or due <= last:
            if last is None:
                kv_set(FUNDING_KEY, due)  # the first run starts the count: nothing before it is known
            return "nothing due"
        self._row()
        with session() as s:
            held = s.exec(select(Structure, Leg).join(Leg, col(Leg.structure_id) == Structure.id).where(
                Structure.broker == self.name, Structure.status == "open", Leg.kind == "perp",
                col(Leg.entry_price).is_not(None), col(Leg.exit_price).is_(None),
            )).all()
            charges = []
            for st, leg in held:
                first = max(last + FUNDING_SECONDS, math.ceil(st.opened_at / FUNDING_SECONDS) * FUNDING_SECONDS)
                payments = 0 if first > due else int((due - first) // FUNDING_SECONDS) + 1
                if not payments:
                    continue
                perp = self.feed.perp(st.underlying)
                if perp is None:
                    return f"no fresh {st.underlying} price to charge funding on: retried"  # nothing booked, nothing skipped
                rate = float(perp.stats.get("funding_rate_pct") or 0.0)
                amount = (1 if leg.side == "buy" else -1) * rate / 100 * perp.mark * leg.size * leg.contract_value * payments
                charges.append((leg, amount))
            acct = s.get(PaperAccount, 1)
            for leg, amount in charges:
                leg.entry_fee += amount
                acct.cash -= amount
                s.add(leg)
            s.add(acct)
            s.commit()
        kv_set(FUNDING_KEY, due)
        return f"funding on {len(charges)} position(s): {sum(a for _, a in charges):+,.4f} paid"

    async def lookup(self, client_order_id: str) -> Fill | None:
        with session() as s:
            rec = s.get(OrderRecord, client_order_id)
        if rec is None or rec.status != "filled" or rec.fill_price is None:
            return None
        return Fill(client_order_id, rec.filled_size, rec.fill_price, rec.fee, rec.exchange_id)

    def _shown(self, symbol: str, side: str) -> float | None:
        """Contracts displayed on the side an order would take, or None when the feed does not say."""
        q = self.feed.quote(symbol) if symbol not in UNDERLYING_OF else None
        if q is None:
            return None
        return q.ask_size if side == "buy" else q.bid_size

    def _book(self, order: LegOrder, price: float, fee: float, cash: float, size: int | None = None) -> Fill:
        """The cash and the order's fill in one transaction: a restart can never see one without the other."""
        size = order.size if size is None else size
        self._row()
        exchange_id = f"paper-{order.client_order_id[-12:]}"
        with session() as s:
            acct = s.get(PaperAccount, 1)
            acct.cash += cash
            acct.fees_paid += fee
            s.add(acct)
            rec = s.get(OrderRecord, order.client_order_id)
            if rec is not None:
                rec.status, rec.fill_price, rec.filled_size, rec.fee = "filled", price, size, fee
                rec.exchange_id, rec.updated_at = exchange_id, time.time()
                s.add(rec)
            s.commit()
        return Fill(order.client_order_id, size, price, fee, exchange_id)

    def reset(self) -> None:
        """A fresh paper account. Refused while a paper structure is open: its legs would be orphaned."""
        with session() as s:
            if s.exec(select(Structure).where(Structure.broker == self.name, col(Structure.status).in_(HELD))).first():
                raise Refused("close every paper structure before resetting the paper account")
            ids = [st.id for st in s.exec(select(Structure).where(Structure.broker == self.name)).all()]
            if ids:
                s.exec(delete(Leg).where(col(Leg.structure_id).in_(ids)))
                s.exec(delete(OrderRecord).where(col(OrderRecord.structure_id).in_(ids)))
                s.exec(delete(TradeCandle).where(col(TradeCandle.structure_id).in_(ids)))
                s.exec(delete(Structure).where(col(Structure.id).in_(ids)))
            s.exec(delete(PaperAccount))
            balance = self.settings().paper_starting_balance
            s.add(PaperAccount(id=1, cash=balance, starting_balance=balance, created_at=time.time()))
            s.commit()
