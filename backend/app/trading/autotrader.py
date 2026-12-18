"""The options auto-trader: one decision per underlying every `INTERVAL_MINUTES`.

  1. room     a broker whose slot is taken is skipped — on paper the strategy's own (it holds an
              underlying once), on Delta any position on it — after the strategies are evaluated
  2. each     every option strategy switched on for the underlying (`app/strategies/`) picks its
              expiry, scores the regime there, and builds its structure if the score clears
              `MIN_SCORE`; a credit is not sold through a scheduled event
  3. filter   only structures passing every check the strategy binds (liquidity, POP, edge at
              realised vol, ...); the best by score, then edge, is the one — the rules decide, no
              model reviews it
  4. size     lots whose worst case is `risk_per_trade_pct` of that broker's equity, scaled by the
              strategy's measured edge and the broker's drawdown (`TradingService.risk_scale`)
  5. open     through `TradingService.open` — the same gate a dashboard click goes through, plus the
              portfolio rules (`trading.risk`)

A cycle that reached a broker is a `Decision` row: what it saw, every strategy it considered and why
each was dropped, and what each broker did. The latest cycle per underlying, skips included, is kept
live in `latest`, so "why did it not trade?" always has an answer without a row per skip.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any

from sqlmodel import col, select

from app.core.db import session
from app.core.events import EventHub
from app.core.models import Decision, Structure
from app.errors import AppError, BrokerError, Refused
from app.options.assess import unit_risk
from app.options.strategies import Plan
from app.settings import Settings
from app.strategies import registry
from app.strategies.base import OptionContext
from app.trading.desk import Desk
from app.trading.risk import AUTO_SOURCES, day_start, per_strategy, trading_day
from app.trading.service import HELD, TradingService

log = logging.getLogger(__name__)
INTERVAL_MINUTES = 15
MIN_SCORE = 60  # the regime fit a strategy needs before it is built
MAX_CANDIDATES = 3
# The least expected value after fees, per unit of the worst case, worth the account's one slot on an
# underlying: a spread risking 20 for an expected 0.2 is not worth holding it.
MIN_EDGE = 0.02
REGIME_KEYS = ("label", "direction", "direction_parts", "metrics", "notes", "gamma")
ONE_BET = ("BTC", "ETH")  # they move as one: an option bet one way on either is a bet on both


def _way(strategy: str) -> int:
    """+1 for an option strategy that bets up, -1 down (its `view`), 0 for any other."""
    plugin = registry.option(strategy)
    return {"bullish": 1, "bearish": -1}.get(plugin.view, 0) if plugin else 0


def lots_for_risk(equity: float, assessment: dict[str, Any], s: Settings) -> int:
    """Lots whose worst case (`unit_risk` of a one-lot assessment) is `risk_per_trade_pct` of equity."""
    risk = unit_risk(assessment)
    if risk <= 0:
        return 0
    return min(s.max_lots, math.floor(equity * s.risk_per_trade_pct / 100 / risk))


def _edge(c: dict[str, Any]) -> float:
    """Expected value at realised volatility after fees both ways, per unit of the worst case."""
    a = c["analysis"]
    ev = (a.get("expected_value_realised") or 0.0) - (a.get("round_trip_fees") or 0.0)
    return ev / a["max_loss"] if a["max_loss"] else ev


async def best_plan(
    desk: Desk, name: str, params: dict[str, Any], ctx: OptionContext, traded: Callable[[float], bool] = lambda expiry: False,
) -> dict[str, Any]:
    """What one strategy would open now: built on every expiry it may trade and at every strike distance it searches
    (`OptionStrategy.search`), scored at that expiry and assessed. Of those passing every required check, the one with the
    most expected per unit risked per day held (`rate`): a structure holds its slot until it expires. With none passing,
    what stopped the one that came closest. The backtest replays through this same function."""
    base = registry.make(name, params)
    key, values = base.search or ("", ())
    variants = [base, *(registry.make(name, params | {key: v}) for v in values if v != getattr(base.p, key))]
    tried: list[dict[str, Any]] = []
    for expiry in base.expiries(ctx):
        if base.once_per_expiry and traded(expiry):
            tried.append({"stage": 0, "status": "already traded on this expiry"})
            continue
        score, reasons = base.score(ctx.regime(expiry))
        seen = {"score": score, "reasons": reasons, "expiry": expiry}
        if score < MIN_SCORE:
            tried.append(seen | {"stage": 1, "status": f"score {score} under {MIN_SCORE}"})
            continue
        for v in variants:
            try:
                plan = v.build(ctx, expiry)
            except Refused as exc:
                tried.append(seen | {"stage": 2, "status": str(exc)})
                continue
            if plan is None:
                tried.append(seen | {"stage": 2, "status": f"the chain for that expiry cannot make a {base.label}"})
                continue
            a = await desk.assess(plan, 1)
            failed = [c["name"] for c in a["checks"] if c["required"] and not c["ok"]]
            edge = _edge(a)
            if failed:
                status = "failed " + ", ".join(failed)
            elif base.edge_gated and edge < MIN_EDGE:
                status = f"expected {100 * edge:+.1f}% of its worst case after fees, under {100 * MIN_EDGE:g}%: not worth the slot"
            else:
                status = "candidate"
            chosen = [f"{key} {getattr(v.p, key):g}, {(expiry - ctx.now) / 3600:.0f}h to expiry: the best of {len(variants)} x expiries"] if key else []
            tried.append(seen | {"stage": 4 if status == "candidate" else 3, "status": status, "plan": plan, "assessment": a,
                                 "rate": edge / max((expiry - ctx.now) / 86_400, 0.25), "reasons": reasons + chosen})
    if not tried:
        return {"status": base.expiry_note()}
    return max(tried, key=lambda t: (t["stage"], t.get("rate", -math.inf)))


def _compact(assessment: dict[str, Any]) -> dict[str, Any]:
    a = {k: v for k, v in assessment["analysis"].items() if k != "curve"}
    legs = [{k: leg[k] for k in ("symbol", "side", "kind", "strike", "price")} for leg in assessment["plan"]["legs"]]
    return {"analysis": a, "legs": legs, "checks": assessment["checks"], "ok": assessment["ok"]}


class AutoTrader:
    def __init__(self, desk: Desk, trading: TradingService, settings: Any, hub: EventHub) -> None:
        self.desk = desk
        self.trading = trading
        self.settings: Any = settings
        self.hub = hub
        # The latest decision per underlying, skips included: shown live and never stored, so "why is
        # it not trading?" has an answer on the page without a row per cycle in the database.
        self.latest: dict[str, dict[str, Any]] = {}

    def brokers(self) -> list[str]:
        s: Settings = self.settings()
        return [b for b in s.active_brokers if s.auto_on(b)]

    async def cycle(self) -> str:
        brokers = self.brokers()  # none is fine: the strategies are still read, and shown, but nothing is opened
        if not registry.enabled(self.settings(), "options"):
            return "no option strategy is switched on"
        out = []
        for underlying in self.settings().underlyings:
            d = await self.decide(underlying, brokers)
            out.append(f"{underlying}: {d['action']}{' ' + d['strategy'] if d['strategy'] else ''}")
        return "; ".join(out)

    @staticmethod
    def _room(broker: str, underlying: str, strategy: str) -> str:
        """Why `broker` cannot take another automatic entry from `strategy` on `underlying`, or "" — checked
        before the strategy is built, so a full slot is a skip that is not written down. On paper the slot is
        the strategy's own; on Delta any position holds it. The heat cap needs the size, so it is the gate's
        (`trading.risk.portfolio_refusal`). On BTC and ETH, which move as one, the broker holds one option structure
        betting each way (its strategy's `view`): on 15-18 Dec one 24h signal bought the same spread on both at once."""
        pair = ONE_BET if underlying in ONE_BET else (underlying,)
        with session() as db:
            held = db.exec(select(Structure).where(
                Structure.broker == broker, col(Structure.underlying).in_(pair), col(Structure.status).in_(HELD),
                col(Structure.source).in_(AUTO_SOURCES),
            )).all()
        same = next((st for st in held if st.underlying == underlying and (not per_strategy(broker) or st.strategy == strategy)), None)
        if same:
            return f"already holds an automatic {underlying} position ({same.strategy})"
        way = _way(strategy)
        twin = next((st for st in held if _way(st.strategy) == way), None) if way and underlying in ONE_BET else None
        return (f"already holds a {'bullish' if way > 0 else 'bearish'} option on {twin.underlying} ({twin.strategy}): "
                "BTC and ETH move as one") if twin else ""

    @staticmethod
    def _traded(strategy: str, underlying: str, expiry: float) -> bool:
        """Whether `strategy` has already opened a structure on this expiry (one that never filled does not count)."""
        with session() as db:
            return db.exec(select(Structure.id).where(
                Structure.strategy == strategy, Structure.underlying == underlying, Structure.expiry == expiry, Structure.status != "failed",
            )).first() is not None

    @staticmethod
    def _stopped_today(underlying: str, since: float) -> set[str]:
        """The strategies an auto structure on this underlying was stopped out of since the day began.
        Re-entering at once buys the same idea into the same market: on 7 Nov the ETH long straddle
        was stopped and re-bought nine times in a morning, each one a fresh loss."""
        with session() as db:
            rows = db.exec(select(Structure.strategy, Structure.close_reason).where(
                Structure.underlying == underlying, Structure.source == "auto", col(Structure.closed_at) >= since,
            )).all()
        return {strategy for strategy, reason in rows if reason.startswith("stop loss")}

    async def decide(self, underlying: str, brokers: list[str]) -> dict[str, Any]:
        s: Settings = self.settings()
        dec = Decision(ts=time.time(), underlying=underlying, action="skip")
        try:
            await self._decide(dec, underlying, brokers, s)
        except AppError as exc:
            dec.action, dec.reason = "skip", str(exc)
        except Exception as exc:  # a bug must not stop the scheduler; it is recorded and shown
            log.exception("auto_decision_failed underlying=%s", underlying)
            dec.action, dec.reason = "error", f"{type(exc).__name__}: {exc}"
        # A skip that never reached a broker (no room, no expiry, no strategy passed) is not written
        # down: `_open` saves its row first, so every attempt on a broker still is.
        self.latest[underlying] = dec.model_dump()
        if dec.action == "skip" and dec.id is None:
            return self.latest[underlying]
        with session() as db:
            db.add(dec)
            db.commit()
            db.refresh(dec)
        level = "error" if dec.action == "error" else "info"
        self.hub.publish(
            "AutoDecision", f"{underlying}: {dec.action}{' ' + dec.strategy if dec.strategy else ''} — {dec.reason}", level,
            decision_id=dec.id, underlying=underlying, action=dec.action, strategy=dec.strategy,
        )
        return dec.model_dump()

    async def _decide(self, dec: Decision, underlying: str, brokers: list[str], s: Settings) -> None:
        full = "auto-trading is off on every active broker" if not brokers else ""
        strategies = {n: p for n, p in registry.enabled(s, "options").items() if s.strategy_on(n, underlying)}
        if not strategies:
            dec.reason = f"no option strategy is switched on for {underlying}"
            return
        dec.spot = self.desk.spot(underlying)
        quotes = self.desk.feed.quotes(underlying)
        if not quotes:
            dec.reason = f"no fresh {underlying} options"
            return
        ctx = self.desk.option_context(underlying, await self.desk.fee_rate(quotes[0].symbol))
        stopped = self._stopped_today(underlying, day_start(s.day_timezone, trading_day(s.day_timezone)))
        considered: list[dict[str, Any]] = []
        passing: list[dict[str, Any]] = []
        plans: dict[str, Plan] = {}
        for name, plugin in strategies.items():
            entry: dict[str, Any] = {"strategy": name, "label": plugin.label}
            considered.append(entry)
            best = await best_plan(self.desk, name, s.config(name).params, ctx, lambda e, n=name: self._traded(n, underlying, e))  # type: ignore[misc]
            plan, assessment, rate = best.pop("plan", None), best.pop("assessment", None), best.pop("rate", None)
            best.pop("stage", None)
            entry |= best
            if assessment is not None:
                entry.update(_compact(assessment))
            if plan is None or entry["status"] != "candidate":
                continue
            score, reasons = entry["score"], entry["reasons"]
            plans[name] = plan
            # The account's own rules, after the strategy's.
            if name in stopped:
                entry["status"] = "stopped out on this underlying earlier today: not re-entered until tomorrow"
                continue
            if not (targets := [b for b in s.strategy_brokers(name) if b in brokers]):
                entry["status"] = "switched to trade on no broker"
                continue
            if len(rooms := {b: why for b in targets if (why := self._room(b, underlying, name))}) == len(targets):
                entry["status"] = "no room: " + "; ".join(f"{b} {why}" for b, why in rooms.items())
                continue
            if plugin.premium == "credit" and (event := s.event_between(ctx.now, plan.expiry)):
                entry["status"] = f"scheduled event at {event} UTC before expiry"
                continue
            entry["status"] = "candidate"
            passing.append(assessment | {"score": score, "reasons": reasons, "rate": rate})
        # The regime score is the gate; among those through it, the most expected per unit risked per day held wins.
        passing.sort(key=lambda c: (c["rate"], c["score"]), reverse=True)
        dec.candidates = considered
        top = passing[:MAX_CANDIDATES]
        chosen = top[0] if top else None
        if full:
            dec.reason = full
            return
        expiry = plans[chosen["strategy"]].expiry if chosen else next((c["expiry"] for c in considered if c.get("expiry")), None)
        if expiry is not None:
            dec.expiry = expiry
            dec.regime = {k: ctx.regime(expiry).get(k) for k in REGIME_KEYS} | {
                "hours_to_expiry": round((expiry - ctx.now) / 3600, 2),
                "scores": {c["strategy"]: {"score": c["score"], "reasons": c["reasons"]} for c in considered if "score" in c},
                "min_score": MIN_SCORE,
            }
        if chosen is None:
            dec.reason = "no strategy passed: " + "; ".join(f"{c['label']} {c.get('status', '')}" for c in considered)
            return
        dec.strategy = chosen["strategy"]
        why = f"rules chose {chosen['label']} (score {chosen['score']})"
        await self._open(dec, plans[chosen["strategy"]], chosen, brokers, why, s)

    async def _open(
        self, dec: Decision, plan: Plan, choice: dict[str, Any], brokers: list[str], why: str, s: Settings,
    ) -> None:
        no_room = {b: why_not for b in brokers if (why_not := self._room(b, plan.underlying, plan.strategy))}
        with session() as db:  # the id makes the request: a re-run of this decision opens nothing twice
            db.add(dec)
            db.commit()
            db.refresh(dec)
        allowed = s.strategy_brokers(plan.strategy)
        orders: dict[str, Any] = {}
        for broker in brokers:
            if broker in no_room:
                orders[broker] = {"refused": no_room[broker]}
                continue
            if broker not in allowed:
                orders[broker] = {"refused": f"{choice['label']} is not switched to trade on {broker}"}
                continue
            try:
                account = await self.trading.brokers[broker].account()
                x, sized = self.trading.risk_scale(broker, plan.strategy, account.equity, plan.underlying)
                if x <= 0:
                    raise Refused(sized)
                qty = lots_for_risk(account.equity * x, choice, s)
                if qty < 1:
                    raise Refused(f"{x * s.risk_per_trade_pct:g}% of equity {account.equity:,.2f} does not cover one lot's worst case {unit_risk(choice):,.2f}")
                qty = min(qty, plan.max_qty or qty)  # the strategy's own cap
                if (shown := self._shown_lots(plan)) is not None and shown < qty:
                    if shown < 1:
                        raise Refused("the book shows less than one lot on a leg")
                    qty = shown
                view = await self.trading.open(broker, plan, qty, "auto", f"auto-{dec.id}", dec.id, f"{why}: {', '.join(choice['reasons'][:4])}")
                orders[broker] = {"structure_id": view["id"], "status": view["status"], "qty": qty, "error": view["error"], "sized": sized}
            except (Refused, BrokerError) as exc:
                orders[broker] = {"refused": str(exc)}
        dec.orders = orders
        opened = [b for b, o in orders.items() if o.get("status") == "open"]
        dec.action = "open" if opened else "skip"
        refusals = "; ".join(f"{b}: {o.get('refused') or o.get('error') or o.get('status')}" for b, o in orders.items() if b not in opened)
        dec.reason = why + (f" — opened on {', '.join(opened)}" if opened else "") + (f" — {refusals}" if refusals else "")

    def _shown_lots(self, plan: Plan) -> int | None:
        """Lots the thinnest leg's touch shows, None when the feed shows no size. An IOC fills that and
        no more, so a larger order fills part of a leg and unwinds the rest, paying fees for nothing."""
        lots = []
        for leg in plan.legs:
            q = self.desk.feed.quote(leg.symbol)
            size = q and (q.ask_size if leg.side == "buy" else q.bid_size)
            if size is not None:
                lots.append(int(size // leg.ratio))
        return min(lots) if lots else None

    @staticmethod
    def decisions(underlying: str = "", action: str = "", limit: int = 50) -> list[dict[str, Any]]:
        with session() as db:
            q = select(Decision)
            if underlying:
                q = q.where(Decision.underlying == underlying)
            if action:
                q = q.where(Decision.action == action)
            return [d.model_dump() for d in db.exec(q.order_by(col(Decision.ts).desc()).limit(min(max(limit, 1), 500))).all()]
