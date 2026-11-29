"""The strategy lab: every signal each strategy gives, traded on its own.

The account holds one automatic position per underlying: when two strategies fire, the better
trade takes the slot and the other is never measured, and a day bias, the heat cap or an earlier
stop refuse more. The lab trades every signal, one open trade per strategy and underlying, with no
broker and no gate but the strategy's own: a position another strategy holds blocks nothing. Each
strategy trades its own paper account, the starting balance of the Settings paper account, sized as
the paper broker sizes (`risk_per_trade_pct` of that account's equity, fees in, margin held). The
exits are the account's:

    perp      the strategy's stop and target on the mark, the guard's trail (`Strategy.trails`), its
              time limit; fees both ways, the spread and funding come off the result (`cost_pct`)
    options   one lot priced where the plan fills; a defined-risk credit held to settlement, a debit
              taking profit at `DEBIT_TAKE_PROFIT_PCT`, everything else settled at expiry on the index

Results are in money on that account, and in R, each strategy's own risk, so every kind compares
with every other: `risk_cash` is what 1R was in money on the size the account took (none when it
could not afford one contract: the R still counts). Two strategies holding one underlying at once
are an overlap, counted pair by pair, with which was right when they pointed opposite ways.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Any

from sqlmodel import col, select

from app.backtest.perp import trailed
from app.core.db import session
from app.core.models import LabTrade, Structure
from app.options.assess import DEBIT_TAKE_PROFIT_PCT, unit_risk
from app.options.pricing import LegSpec, net_premium, payoff
from app.options.strategies import Plan
from app.settings import Settings
from app.strategies.base import Decision, Strategy
from app.trading import edge
from app.trading.risk import direction, trading_day

OPTION_MATCH_SECONDS = 120  # the account's structure opened in the same cycle as the lab's trade
TRADES_SHOWN = 1000  # newest first; the page pages through them
TOO_SMALL = "its account cannot afford one contract at this risk: measured in R only"


def trade_id(strategy: str, symbol: str, bar_time: int) -> str:
    """The perp lab trade's id: the runner's request id for the same signal."""
    return f"{strategy}:{symbol}:{bar_time}"


class Lab:
    def __init__(self, trading: Any, settings: Any) -> None:
        self.trading = trading
        self.settings: Any = settings  # () -> Settings

    def account(self, strategy: str) -> tuple[float, float]:
        """The strategy's own paper account: its equity (the starting balance plus what its closed
        trades made) and what is free of the margin its open trades hold."""
        s: Settings = self.settings()
        with session() as db:
            rows = db.exec(select(LabTrade.status, LabTrade.r, LabTrade.risk_cash, LabTrade.margin).where(LabTrade.strategy == strategy)).all()
        equity = max(0.0, s.paper_starting_balance + sum(r * cash for status, r, cash, _ in rows if status == "closed" and r is not None))
        return equity, max(0.0, equity - sum(margin for status, _, _, margin in rows if status == "open"))

    @staticmethod
    def _busy(strategy: str, underlying: str) -> bool:
        with session() as db:
            return db.exec(select(LabTrade.id).where(
                LabTrade.strategy == strategy, LabTrade.underlying == underlying, LabTrade.status == "open",
            )).first() is not None

    # -- entries ---------------------------------------------------------------------------------

    def perp(
        self, strategy: Strategy, symbol: str, underlying: str, bar_time: int, d: Decision, cost_pct: float,
        contract_value: float, fee_rate: float,
    ) -> None:
        """A perpetual signal, traded unless this strategy already holds one here. It enters where the
        account would — the ask for a long, the bid for a short, now — not at the close it decided on;
        a market already past the stop or the target is no longer the trade it planned."""
        if not d.side or not d.entry or d.stop is None or d.target is None or self._busy(strategy.name, underlying):
            return
        quote = self.trading.book(symbol)
        entry = ((quote[1] if d.side == "buy" else quote[0]) or quote[2]) if quote else d.entry
        if not (d.stop < entry < d.target if d.side == "buy" else d.target < entry < d.stop):
            return
        tid = trade_id(strategy.name, symbol, bar_time)
        leverage = self.settings().paper_leverage
        qty = self.trading.perp_size(*self.account(strategy.name), entry, d.stop, contract_value, fee_rate, leverage)
        with session() as db:
            if db.get(LabTrade, tid) is not None:
                return
            now = time.time()
            db.add(LabTrade(
                id=tid, strategy=strategy.name, family="perp", underlying=underlying, symbol=symbol,
                direction=1 if d.side == "buy" else -1, opened_at=now, entry=entry, stop=d.stop, initial_stop=d.stop,
                target=d.target, peak=entry, cost_pct=cost_pct, trails=strategy.trails,
                until=now + strategy.max_hold_hours * 3600, qty=qty, margin=qty * contract_value * entry / leverage,
                risk_cash=qty * contract_value * abs(entry - d.stop), note="" if qty else TOO_SMALL, reason=d.reason[:300],
            ))
            db.commit()

    def note(self, tid: str, note: str) -> None:
        """What the account did with this signal, when it did not take it."""
        with session() as db:
            row = db.get(LabTrade, tid)
            if row is not None and row.status == "open":
                row.note = note[:300]
                db.add(row)
                db.commit()

    def option(self, plan: Plan, assessment: dict[str, Any], lots: int, note: str = "", why: str = "") -> None:
        """An option structure that passed its strategy's score and checks, as `lots` (what the
        strategy's own account risks on it), capped by the margin that account has free."""
        if self._busy(plan.strategy, plan.underlying):
            return
        a = assessment["analysis"]
        unit = unit_risk(assessment)
        lots = min(lots, math.floor(self.account(plan.strategy)[1] / unit)) if unit > 0 else 0
        net_delta = sum((1 if leg.side == "buy" else -1) * leg.ratio * (leg.delta or 0.0) for leg in plan.legs)
        now = time.time()
        with session() as db:
            db.add(LabTrade(
                id=f"{plan.strategy}:{plan.underlying}:{int(now)}", strategy=plan.strategy, family="options",
                underlying=plan.underlying, opened_at=now, note=(note if lots else f"{note} — {TOO_SMALL}".removeprefix(" — "))[:300],
                qty=lots, margin=lots * unit, risk_cash=lots * unit, direction=direction(net_delta), reason=why[:300],
                expiry=plan.expiry, worst_case=unit, fees=a["round_trip_fees"],
                settle=a["net_premium"] > 0 and a["max_loss"] is not None,
                legs=[{"symbol": leg.symbol, "kind": leg.kind, "strike": leg.strike, "side": leg.side, "size": leg.ratio,
                       "price": leg.price, "contract_value": leg.contract_value} for leg in plan.legs],
            ))
            db.commit()

    # -- exits -----------------------------------------------------------------------------------

    async def check(self) -> str:
        now = time.time()
        with session() as db:
            rows = db.exec(select(LabTrade).where(LabTrade.status == "open")).all()
        closed = 0
        for row in rows:
            done = self._perp_exit(row, now) if row.family == "perp" else self._option_exit(row, now)
            if done:
                closed += 1
        return f"{len(rows) - closed} open, {closed} closed"

    def _perp_exit(self, row: LabTrade, now: float) -> bool:
        quote = self.trading.book(row.symbol)
        if quote is None or not row.entry or row.initial_stop is None or row.stop is None:
            return False
        mark, side = quote[2], row.direction
        if row.trails:
            row.peak = max(row.peak or row.entry, mark) if side > 0 else min(row.peak or row.entry, mark)
            row.stop = trailed(side, row.entry, abs(row.entry - row.initial_stop), row.stop, row.peak, row.cost_pct)
        if (mark - row.stop) * side <= 0:
            why = "trailing stop" if row.stop != row.initial_stop else "stop loss"
        elif row.target and (mark - row.target) * side >= 0:
            why = "target"
        elif row.until and now >= row.until:
            why = "max hold reached"
        else:
            self._save(row)
            return False
        risk_pct = 100 * abs(row.entry - row.initial_stop) / row.entry
        row.pnl_pct = side * 100 * (mark - row.entry) / row.entry - row.cost_pct
        self._close(row, now, why, row.pnl_pct / risk_pct if risk_pct else 0.0, exit_price=mark)
        return True

    def _option_exit(self, row: LabTrade, now: float) -> bool:
        specs = [LegSpec(leg["kind"], leg["strike"], leg["side"], leg["size"], leg["price"], leg["contract_value"]) for leg in row.legs or []]
        risk = row.worst_case or 0.0
        if row.expiry is not None and now >= row.expiry:
            spot = self.trading.feed.spot(row.underlying)
            if not spot:
                return False
            pnl = payoff(specs, spot) - row.fees
            self._close(row, now, f"settled at expiry on {spot:,.2f}", pnl / risk if risk else 0.0, pnl_usd=pnl)
            return True
        if row.settle:
            return False
        debit = -net_premium(specs)
        if debit <= 0:
            return False  # an unbounded credit has no lab exit before expiry: none trades now
        value = 0.0
        for leg in row.legs or []:
            quote = self.trading.book(leg["symbol"])
            touch = quote and (quote[0] if leg["side"] == "buy" else quote[1])
            if not touch:
                return False  # no fair price on a leg: nothing is decided on it
            value += (1 if leg["side"] == "buy" else -1) * touch * leg["size"] * leg["contract_value"]
        pnl = value - debit - row.fees
        if pnl < debit * DEBIT_TAKE_PROFIT_PCT / 100:
            return False
        self._close(row, now, f"take profit: {DEBIT_TAKE_PROFIT_PCT:g}% of the premium", pnl / risk if risk else 0.0, pnl_usd=pnl)
        return True

    @staticmethod
    def _save(row: LabTrade) -> None:
        with session() as db:
            db.add(row)
            db.commit()

    def _close(self, row: LabTrade, now: float, why: str, r: float, exit_price: float | None = None, pnl_usd: float | None = None) -> None:
        row.status, row.closed_at, row.exit_reason, row.r, row.exit_price = "closed", now, why, round(r, 4), exit_price
        if pnl_usd is not None and row.worst_case:
            row.pnl_pct = 100 * pnl_usd / row.worst_case
        self._save(row)

    # -- the record ------------------------------------------------------------------------------

    @staticmethod
    def _load(since: float, strategy: str = "") -> list[tuple[LabTrade, bool]]:
        """The lab's trades opened since `since` (one strategy's, or all), oldest first, each with
        whether the account took the same signal."""
        with session() as db:
            q = select(LabTrade).where(col(LabTrade.opened_at) >= since)
            rows = db.exec((q.where(LabTrade.strategy == strategy) if strategy else q).order_by(col(LabTrade.opened_at))).all()
            auto = db.exec(select(Structure.request_id, Structure.strategy, Structure.underlying, Structure.opened_at).where(
                Structure.source == "auto", col(Structure.opened_at) >= since - OPTION_MATCH_SECONDS, Structure.status != "failed",
            )).all()
        requests = {req for req, *_ in auto}
        return [(row, _taken(row, requests, auto)) for row in rows]

    @staticmethod
    def stats(start: float, days: float = 30) -> dict[str, Any]:
        """Each strategy's record on every signal, on its own account of `start`, what the real
        account took of it, and the overlaps."""
        trades = [_view(row, taken) for row, taken in Lab._load(time.time() - days * 86_400)]
        by: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for t in trades:
            by[t["strategy"]].append(t)
        strategies = [_record(name, ts, edge.measure([t["r"] for t in ts if t["r"] is not None]), start) for name, ts in by.items()]
        strategies.sort(key=lambda x: x["pnl"], reverse=True)
        pairs = overlaps(trades)
        return {
            "days": days, "strategies": strategies, "pairs": pairs,
            "totals": {
                "trades": len(trades), "open": sum(t["status"] == "open" for t in trades),
                "taken": sum(t["taken"] for t in trades),
                "overlaps": sum(p["overlaps"] for p in pairs), "opposite": sum(p["opposite"] for p in pairs),
            },
            "trades": list(reversed(trades))[:TRADES_SHOWN],
        }


    @staticmethod
    def detail(strategy: str, start: float, tz: str, days: float = 30) -> dict[str, Any]:
        """One strategy's whole record: its account, every signal it traded with the numbers the account's
        own positions show (size, entry, exit, stop, target, P&L, why), and the same results cut by day,
        coin and way out."""
        trades = [_view(row, taken, full=True) for row, taken in Lab._load(time.time() - days * 86_400, strategy)]
        closed = sorted((t for t in trades if t["r"] is not None), key=lambda t: t["closed_at"])
        equity = start
        for t in closed:
            equity += t["pnl"]
            t["equity_after"] = round(equity, 2)
        record = _record(strategy, trades, edge.measure([t["r"] for t in closed]), start) if trades else None
        return {
            "strategy": strategy, "days": days, "start": start, "record": record,
            "daily": _cut(closed, lambda t: trading_day(tz, t["closed_at"]), "day"),
            "coins": _cut(closed, lambda t: t["underlying"], "coin"),
            "exits": _cut(closed, lambda t: t["exit_reason"].split(" on ")[0].split(":")[0] or "other", "exit"),
            "trades": list(reversed(trades))[:TRADES_SHOWN],
        }


def _cut(closed: list[dict[str, Any]], key: Any, name: str) -> list[dict[str, Any]]:
    """The closed trades grouped by `key`: how many, how many won, the money and the R they made."""
    out: dict[str, dict[str, Any]] = {}
    for t in closed:
        g = out.setdefault(key(t), {name: key(t), "trades": 0, "wins": 0, "pnl": 0.0, "r": 0.0})
        g["trades"] += 1
        g["wins"] += t["r"] > 0
        g["pnl"] = round(g["pnl"] + t["pnl"], 2)
        g["r"] = round(g["r"] + t["r"], 3)
    return sorted(out.values(), key=lambda g: g[name] if name == "day" else -g["trades"])


def _taken(row: LabTrade, requests: set[str], auto: list[Any]) -> bool:
    if row.family == "perp":
        return row.id in requests
    return any(s == row.strategy and u == row.underlying and abs(o - row.opened_at) <= OPTION_MATCH_SECONDS for _, s, u, o in auto)


def _view(row: LabTrade, taken: bool, full: bool = False) -> dict[str, Any]:
    """A trade as the page gets it; `full` adds what its own detail shows: why, the legs, the margin."""
    return row.model_dump(exclude={"trails", "peak"} if full else {"legs", "trails", "cost_pct", "peak", "margin", "reason"}) | {
        "taken": taken, "pnl": None if row.r is None else round(row.r * row.risk_cash, 2),
    }


def _record(name: str, ts: list[dict[str, Any]], measured: dict[str, Any], start: float) -> dict[str, Any]:
    done = sorted((t for t in ts if t["r"] is not None), key=lambda t: t["closed_at"])
    rs = [t["r"] for t in done]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    equity = peak = start
    deepest = 0.0
    curve = []  # the account's equity as each trade closed
    for t in done:
        equity += t["pnl"]
        peak = max(peak, equity)
        deepest = max(deepest, 100 * (peak - equity) / peak)
        curve.append([t["closed_at"], round(equity, 2)])
    taken = [t for t in done if t["taken"]]
    skipped = [t for t in done if not t["taken"]]
    return {
        "strategy": name, "family": ts[0]["family"], "trades": len(done), "open": len(ts) - len(done),
        "wins": len(wins), "win_rate": round(100 * len(wins) / len(done), 1) if done else None,
        "avg_r": round(sum(rs) / len(rs), 3) if rs else None, "total_r": round(sum(rs), 3),
        "start": start, "equity": round(equity, 2), "pnl": round(equity - start, 2), "return_pct": round(100 * (equity - start) / start, 2),
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "max_drawdown_pct": round(deepest, 2), "best_r": max(rs, default=None), "worst_r": min(rs, default=None),
        "taken": len(taken), "taken_r": round(sum(t["r"] for t in taken), 3),
        "skipped": len(skipped), "skipped_r": round(sum(t["r"] for t in skipped), 3),
        "verdict": measured["verdict"], "ci_low_r": measured["ci_low_r"], "ci_high_r": measured["ci_high_r"],
        "curve": curve,
    }


def overlaps(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every pair of strategies that held the same underlying at the same time: how often, how often
    they pointed opposite ways, and which was right when they did."""
    now = time.time()
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    by_underlying: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        by_underlying[t["underlying"]].append(t)
    for held in by_underlying.values():
        held.sort(key=lambda t: t["opened_at"])
        for i, a in enumerate(held):
            a_end = a["closed_at"] or now
            for b in held[i + 1:]:
                if b["opened_at"] >= a_end:
                    break  # sorted by open: nothing later overlaps a either
                if b["strategy"] == a["strategy"]:
                    continue
                x, y = sorted((a, b), key=lambda t: t["strategy"])
                p = pairs.setdefault((x["strategy"], y["strategy"]), {
                    "a": x["strategy"], "b": y["strategy"], "overlaps": 0, "same": 0, "opposite": 0, "neutral": 0,
                    "a_won": 0, "b_won": 0, "both_won": 0, "both_lost": 0, "a_r": 0.0, "b_r": 0.0,
                })
                p["overlaps"] += 1
                if not x["direction"] or not y["direction"]:
                    p["neutral"] += 1
                    continue
                if x["direction"] == y["direction"]:
                    p["same"] += 1
                    continue
                p["opposite"] += 1
                if x["r"] is None or y["r"] is None:
                    continue  # still open: who was right is not known yet
                p["a_r"] = round(p["a_r"] + x["r"], 3)
                p["b_r"] = round(p["b_r"] + y["r"], 3)
                key = "both_won" if x["r"] > 0 and y["r"] > 0 else "a_won" if x["r"] > 0 else "b_won" if y["r"] > 0 else "both_lost"
                p[key] += 1
    return sorted(pairs.values(), key=lambda p: (p["opposite"], p["overlaps"]), reverse=True)
