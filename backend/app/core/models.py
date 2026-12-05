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
    ai: Any = Field(default=None, sa_column=Column(JSON))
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


class AiBrief(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    ts: float = Field(index=True)
    underlying: str
    kind: str = "options"  # which desk asked: options | market
    model: str = ""
    content: Any = Field(default=None, sa_column=Column(JSON))
    error: str = ""
    latency_ms: int | None = None


class DayRisk(SQLModel, table=True):
    """Each broker's trading day: the equity it started at and, once the loss limit fires, why it stopped."""

    broker: str = Field(primary_key=True)
    day: str = Field(primary_key=True)
    start_equity: float
    halted: str = ""


class OptionsHistory(SQLModel, table=True):
    """One row per underlying per minute: what the ATM IV and put/call charts draw. Kept 30 days."""

    underlying: str = Field(primary_key=True)
    ts: float = Field(primary_key=True)
    spot: float | None = None
    atm_iv: float | None = None
    near_atm_iv: float | None = None
    skew_25d: float | None = None
    pcr_oi: float | None = None
    pcr_volume: float | None = None
    call_oi: float | None = None
    put_oi: float | None = None
    max_pain: float | None = None
    implied_move_pct: float | None = None
    # Gamma exposure (`options.gex`): its sign is the regime, the flip and walls where it changes.
    net_gex: float | None = None
    gamma_flip: float | None = None
    gex_call_wall: float | None = None
    gex_put_wall: float | None = None
    # Option premium in USD that crossed the spread since the row before (the trade tape).
    call_bought: float | None = None
    call_sold: float | None = None
    put_bought: float | None = None
    put_sold: float | None = None


class FlowBar(SQLModel, table=True):
    """One minute of the perpetual's tape (`market.tape`): the footprint, the delta and the resting
    book near the mid. Ticks are never stored; this is the finest grain kept, for `FLOW_DAYS`."""

    symbol: str = Field(primary_key=True)
    time: int = Field(primary_key=True)  # minute open, unix seconds
    open: float
    high: float
    low: float
    close: float
    volume: float  # contracts that traded
    buy: float  # of which a buyer crossed the spread
    sell: float
    trades: int
    max_trade: float
    levels: Any = Field(default=None, sa_column=Column(JSON))  # [[price step, bought, sold], ...]
    bid_depth: float | None = None  # resting size within 0.5% of the mid, mean over the minute
    ask_depth: float | None = None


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


class LabTrade(SQLModel, table=True):
    """One strategy's signal traded on its own (`trading.lab`): never sent to a broker, never in an
    account. Every signal is one, whether the account took it or not, so strategies are measured
    on all they said, not only on what won the slot. Kept `DECISION_RETENTION_DAYS`."""

    id: str = Field(primary_key=True)  # perp: "<strategy>:<symbol>:<bar_time>", the runner's request id
    strategy: str = Field(index=True)
    family: str  # perp | options
    underlying: str = Field(index=True)
    direction: int  # +1 long the underlying, -1 short, 0 neutral
    status: str = Field(default="open", index=True)  # open | closed
    opened_at: float = Field(index=True)
    closed_at: float | None = None
    note: str = ""  # what the account did with the same signal, when it did not take it
    reason: str = ""  # why the strategy gave the signal: its own words, as the account would have been told
    exit_reason: str = ""
    r: float | None = None  # the result in multiples of the risk, after costs
    pnl_pct: float | None = None  # perp: % of notional; options: % of the worst case
    version: int = 1  # the strategy's `version` when the signal fired: sizing reads the current one only
    qty: float = 0.0  # perp: contracts; options: lots — what the strategy's own account took
    margin: float = 0.0  # what the open trade holds of that account (a perp's margin, an option's worst case)
    risk_cash: float = 0.0  # what 1R is in money on that size: pnl = r x risk_cash
    # perp
    symbol: str = ""
    entry: float | None = None
    stop: float | None = None
    initial_stop: float | None = None
    target: float | None = None
    peak: float | None = None
    cost_pct: float = 0.0  # fees both ways, the spread and funding: what a result is charged
    fee_pct: float = 0.0  # fees both ways alone: where the guard puts a trailed stop's break-even
    trails: bool = True
    until: float | None = None  # the strategy's time limit
    exit_price: float | None = None
    # options: one lot, priced where the plan would fill
    expiry: float | None = None
    legs: Any = Field(default=None, sa_column=Column(JSON))  # [{symbol, kind, strike, side, units, price}]
    worst_case: float | None = None  # per lot, fees included (`assess.unit_risk`)
    fees: float = 0.0
    settle: bool = False  # a defined-risk credit: held to settlement, as the guard holds it


class DailyBias(SQLModel, table=True):
    """The bias the desk gave a UTC day once it had opened (`analysis.bias`), and, once it ended,
    whether the day went that way. What its hit rate is measured from. Kept two years."""

    underlying: str = Field(primary_key=True)
    day: int = Field(primary_key=True)  # UTC midnight, unix seconds
    ts: float
    score: float
    label: str  # bullish | bearish | neutral
    style: str  # range | trend | mixed
    gamma: str | None = None
    open: float
    reasons: Any = Field(default=None, sa_column=Column(JSON))
    close: float | None = None
    ret_pct: float | None = None
    correct: bool | None = None
