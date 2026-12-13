"""Database tables. SQLite through SQLModel; the engine process is the only writer."""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


class KV(SQLModel, table=True):
    """Runtime settings, toggles and secrets the process generates for itself (the session key)."""

    key: str = Field(primary_key=True)
    value: Any = Field(sa_column=Column(JSON))


class PaperAccount(SQLModel, table=True):
    id: int = Field(default=1, primary_key=True)
    cash: float  # premium received and paid, fees taken: the wallet before open positions are marked
    starting_balance: float
    fees_paid: float = 0.0
    created_at: float


class Structure(SQLModel, table=True):
    """One options trade: every leg opened together and closed together.

    Cash is signed from the account's side: `entry_cash` > 0 is a credit received, < 0 a debit paid.
    Realised P&L is entry_cash + exit_cash - fees."""

    id: str = Field(primary_key=True)
    broker: str = Field(index=True)
    underlying: str
    strategy: str
    strategy_version: int | None = None  # the strategy's `version` when it opened: a changed rule shows in history
    source: str  # "auto" | "manual"
    status: str = Field(index=True)  # opening | open | closing | closed | failed | error
    expiry: float
    qty: int  # lots: every leg's size is its ratio x qty
    entry_spot: float | None = None
    exit_spot: float | None = None
    entry_cash: float = 0.0
    exit_cash: float = 0.0
    fees: float = 0.0
    pnl: float | None = None  # realised, once closed
    max_profit: float | None = None  # None = unlimited
    max_loss: float | None = None  # None = unlimited; a positive number of dollars
    margin: float = 0.0
    take_profit_pct: float
    stop_loss_pct: float
    mark_pnl: float | None = None  # what closing now would book, refreshed by the guard
    marked_at: float | None = None
    opened_at: float
    closed_at: float | None = Field(default=None, index=True)
    close_reason: str = ""
    error: str = ""
    decision_id: int | None = None
    request_id: str = ""
    # A directional position on the perpetual: one "perp" leg, closed when the mark reaches the
    # level its strategy set. Options structures leave these None and exit on P&L.
    stop_price: float | None = None
    target_price: float | None = None
    reason: str = ""  # why it was opened: the strategy's own sentence
    stop_order_id: str = ""  # the exchange's id for the stop it holds for this position, if any
    # The trailing stop (`TradingService.trail`): the strategy's own stop, the best mark since entry,
    # and how many times the stop has moved — which also names each re-placed exchange stop.
    initial_stop: float | None = None
    peak_price: float | None = None
    stop_moves: int = 0
    # An options structure the strategy closes at the market from this time, before `expiry` (its legs may
    # expire on different days): the guard's time exit, and no settlement of a leg that has not expired.
    exit_at: float | None = None
    loss_limit_usd: float | None = None  # the strategy's hard loss limit in money: the guard's stop, over `stop_loss_pct`
    adjustments: int = 0  # how many times the strategy has rolled a leg of it (`TradingService.adjust`)
    # The fill against the price decided on, in R of the worst case: > 0 better than planned. A
    # perpetual's against its signal close, a structure's against its plan's prices; None for a click.
    slippage_r: float | None = None


class Leg(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    structure_id: str = Field(index=True, foreign_key="structure.id")
    idx: int
    symbol: str
    kind: str  # call | put | perp
    strike: float  # 0 for a perp
    side: str  # buy | sell (the opening side)
    size: int  # contracts
    contract_value: float
    entry_price: float | None = None
    exit_price: float | None = None
    entry_fee: float = 0.0
    exit_fee: float = 0.0
    expiry: float | None = None  # this contract's own expiry, when it differs from the structure's


class TradeCandle(SQLModel, table=True):
    """A trade's track (`trading.track`): one 5-minute candle of the price it was held through, from its
    fill in to its fill out, with the P&L it showed in that time. Kept with the trade."""

    structure_id: str = Field(primary_key=True, foreign_key="structure.id")
    t: int = Field(primary_key=True)  # the candle's open, unix seconds, on the 5-minute clock
    open: float
    high: float
    low: float
    close: float
    pnl: float  # the last P&L read in the candle
    pnl_high: float
    pnl_high_at: float
    pnl_low: float
    pnl_low_at: float


class OrderRecord(SQLModel, table=True):
    """Every order sent to a broker, keyed by the id the broker is idempotent on."""

    client_order_id: str = Field(primary_key=True)
    structure_id: str = Field(index=True)
    broker: str
    purpose: str  # open | close | unwind
    symbol: str
    side: str
    size: int
    limit_price: float
    status: str  # pending | filled | failed | unknown
    fill_price: float | None = None
    filled_size: int = 0
    fee: float = 0.0
    exchange_id: str = ""
    error: str = ""
    created_at: float = Field(index=True)
    updated_at: float


class Decision(SQLModel, table=True):
    """One auto-trader cycle for one underlying: what it saw, what it considered and what it did."""

    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(index=True)
    underlying: str
    action: str  # open | skip | error
    strategy: str = ""
    reason: str = ""
    expiry: float | None = None
    spot: float | None = None
    regime: Any = Field(default=None, sa_column=Column(JSON))
    candidates: Any = Field(default=None, sa_column=Column(JSON))
    orders: Any = Field(default=None, sa_column=Column(JSON))  # per broker: structure id or refusal


class EventLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(index=True)
    type: str = Field(index=True)
    level: str  # info | warning | error
    message: str
    data: Any = Field(default=None, sa_column=Column(JSON))
    read_at: float | None = None  # when it was read as a notification


class Bar(SQLModel, table=True):
    symbol: str = Field(primary_key=True)
    interval: str = Field(primary_key=True)
    time: int = Field(primary_key=True)  # bar open, unix seconds
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class DayRisk(SQLModel, table=True):
    """Each broker's trading day: the equity it started at and, once the loss limit fires, why it stopped."""

    broker: str = Field(primary_key=True)
    day: str = Field(primary_key=True)
    start_equity: float
    halted: str = ""


class SignalLog(SQLModel, table=True):
    """A directional strategy's answer on a closed bar that said something: a signal (and what each
    broker did with it) or an error. Bars where it saw nothing are not stored, only shown live."""

    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(index=True)
    strategy: str = Field(index=True)
    symbol: str
    interval: str
    bar_time: int
    side: str = ""
    action: str  # open | skip | error
    reason: str = ""
    entry: float | None = None
    stop: float | None = None
    target: float | None = None
    rr: float | None = None
    orders: Any = Field(default=None, sa_column=Column(JSON))
