"""The engine: every component, wired once, and every timed job on one scheduler.

It is the only writer of trading state, settings and toggles, inside one process, so nothing needs
a cross-process lock. Run the backend as a single worker (`uvicorn app.main:app`, no `--workers`):
a second process would be a second engine trading the same accounts.

Fail closed at start: auto-trading on Delta is switched off every time the engine starts, a
structure the last process left half-opened or half-closed goes to `error` to be looked up and
closed, and a second engine on the same database refuses to start.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import time
from pathlib import Path
from typing import Any

from sqlmodel import col, delete, select

from app.ai.analyst import Analyst
from app.ai.llm import LLM
from app.analysis.service import BIAS_DAYS, FLOW_DAYS, OPTIONS_HISTORY_DAYS, MarketDesk, store_flow_bars
from app.brokers.base import Broker
from app.brokers.delta import DeltaBroker
from app.brokers.paper import PaperBroker
from app.config import Config
from app.core import logstore, security
from app.core.db import kv_get, kv_set, maintain, session
from app.core.events import EventHub
from app.core.models import (
    AiBrief,
    DailyBias,
    DayRisk,
    Decision,
    EventLog,
    FlowBar,
    LabTrade,
    Leg,
    OptionsHistory,
    OrderRecord,
    SignalLog,
    Structure,
)
from app.core.scheduler import Scheduler
from app.errors import AppError, BrokerError, Refused, SettingsError
from app.market import recorder
from app.market.delta import DeltaClient
from app.market.feed import OPTIONS_REFRESH, MarketFeed
from app.notify import report
from app.notify.notifier import Notifier
from app.settings import (
    DELTA_ROUTING_FIELDS,
    ENVIRONMENTS,
    Settings,
    apply_changes,
    changed_fields,
    clear_delta_credentials,
    from_stored,
)
from app.trading.autotrader import INTERVAL_MINUTES, AutoTrader
from app.trading.desk import Desk
from app.trading.guard import Guard
from app.trading.lab import Lab
from app.trading.reconcile import Reconciler
from app.trading.risk import halt_reason, kill_state, reconcile_reason, set_halt, set_kill
from app.trading.runner import StrategyRunner
from app.trading.service import HELD, TradingService

log = logging.getLogger(__name__)

EVENT_RETENTION_DAYS = 30
DECISION_RETENTION_DAYS = 90
CHAIN_RECORD_SECONDS = 300
AI_BRIEF_MINUTES = 30
RECONCILE_SECONDS = 300
SCHEDULE_FIELDS = ("daily_report_hour", "day_timezone")


class AlreadyRunning(RuntimeError):
    """Another engine holds this database: two would trade the same accounts twice."""


class Engine:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.chain_dir = Path(cfg.db_path).parent / "chains"
        self.started_at = time.time()
        self.hub = EventHub()
        self.scheduler = Scheduler()
        stored = from_stored(kv_get("settings") or {})
        self._settings = stored.model_copy(update={"auto_delta": False})  # off at every start
        kv_set("settings", self._settings.model_dump())

        s = self._settings
        self.feed = MarketFeed(*ENVIRONMENTS[s.data_env], s.underlyings, record=s.data_env == "live")
        self.desk = Desk(self.feed, self.settings)
        self.delta = DeltaBroker(DeltaClient(ENVIRONMENTS[s.delta_env][0], s.delta_api_key, s.delta_api_secret))
        self.paper = PaperBroker(self.feed, self.settings, self.desk.fee_rate)
        self.brokers: dict[str, Broker] = {"paper": self.paper, "delta": self.delta}
        self.trading = TradingService(self.feed, self.desk, self.brokers, self.settings, self.hub)
        self.guard = Guard(self.trading, self.settings, self.hub)
        self.reconciler = Reconciler(self.brokers, self.settings, self.hub)
        self.llm = LLM(self.settings)
        self.analyst = Analyst(self.llm, self.settings, self.hub)
        self.auto = AutoTrader(self.desk, self.trading, self.settings, self.hub)
        self.market = MarketDesk(self.feed, self.settings, self.hub)
        self.runner = StrategyRunner(self.trading, self.market, self.settings, self.hub)
        self.lab = Lab(self.trading, self.settings)
        self.notifier = Notifier(self.settings)
        self.hub.subscribe("notifier", self.notifier.on_event)
        self._lock_file: Any = None

    def settings(self) -> Settings:
        return self._settings

    # -- lifecycle -----------------------------------------------------------------------------

    def _take_lock(self) -> None:
        """One engine per database, enforced: an exclusive lock on a file beside it, held for life."""
        path = Path(self.cfg.db_path).with_suffix(".engine.lock")
        handle = path.open("w")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise AlreadyRunning(f"another engine is running on {self.cfg.db_path}: run the backend as a single worker") from None
        self._lock_file = handle

    async def start(self) -> None:
        await self.hub.start()
        if self.cfg.engine_enabled:
            self._take_lock()
            if recovered := self.trading.recover():
                log.warning("structures_recovered ids=%s", ",".join(recovered))
            cleaned = await asyncio.to_thread(self.feed.clean_stored)
            if any(cleaned.values()):
                log.warning("bad_bars_cleaned dropped=%s trimmed=%s", cleaned["dropped"], cleaned["trimmed"])
            self.feed.start()
            self._schedule()
            self.scheduler.start()
        self.hub.publish("EngineStarted", f"engine started; brokers active: {', '.join(self._settings.active_brokers)}")

    async def stop(self) -> None:
        self.scheduler.shutdown()
        if self._lock_file is not None:
            self._lock_file.close()  # closing releases the lock
            self._lock_file = None
        await self.feed.stop()
        await self.delta.client.aclose()
        await self.notifier.aclose()
        await self.hub.stop()

    def _schedule(self) -> None:
        s, sch = self._settings, self.scheduler
        sch.every("market.refresh", "Option chains and prices (REST)", OPTIONS_REFRESH, self.feed.refresh, run_now=True)
        sch.every("market.bars", "Store 15m bars (a year)", 300, self.feed.collect_bars, run_now=True)
        sch.every("market.base", "Store 1m base bars (30 days)", 30, lambda: self.feed.collect_bars("1m"), run_now=True)
        sch.every("market.flow", "Store the tape's finished minutes (footprint, delta, book)", 20, self.store_flow)
        sch.every("market.bias", "Record each day's bias, mark the days that ended", 900, self.market.record_bias)
        sch.every("options.history", "Record the options book each minute", 60, self.market.record_options)
        sch.every("market.chains", "Record every option quote for backtests (90 days)", CHAIN_RECORD_SECONDS, self.record_chains)
        sch.every("market.analyst", "Market analysis and insights", 300, self.market.analyse)
        sch.every("strategies.run", "Directional strategies on closed bars", 20, self.runner.run)
        sch.every("guard.structures", "Exits: take profit, stop loss, expiry", 5, self.guard.check_structures)
        sch.every("guard.daily", "Daily loss limit", 30, self.guard.check_daily_loss, run_now=True)
        sch.every("paper.funding", "Funding on paper perpetuals (each 8h settlement)", 60, self.paper.charge_funding)
        sch.every("lab.exits", "Strategy lab: every signal's own trade, closed at its exits", 10, self.lab.check)
        sch.every("auto.cycle", "Option strategies decision", INTERVAL_MINUTES * 60, self.auto.cycle)
        sch.every("reconcile", "Delta positions against the desk", RECONCILE_SECONDS, self.reconciler.run, run_now=True)
        sch.every("ai.brief", "AI market brief", AI_BRIEF_MINUTES * 60, self.brief_job)
        sch.daily("report.daily", "Daily report", s.daily_report_hour, 0, s.day_timezone, self.scheduled_report)
        sch.every("live.prices", "Live prices to dashboards", 2, self.push_prices)
        sch.every("housekeeping", "Prune old events and decisions", 3600, self.housekeeping)

    # -- settings ------------------------------------------------------------------------------

    async def update_settings(self, changes: dict[str, Any], confirm: str = "") -> Settings:
        new = apply_changes(self._settings, changes, confirm)
        if new.is_real_money and not self._settings.is_real_money and security.using_default_pin():
            raise SettingsError("change the dashboard PIN from the published default before trading real money")
        return await self._apply(new)

    async def clear_delta_credentials(self) -> Settings:
        return await self._apply(clear_delta_credentials(self._settings))

    async def _apply(self, new: Settings) -> Settings:
        old, changed = self._settings, changed_fields(self._settings, new)
        if not changed:
            return old
        self._settings = new
        kv_set("settings", new.model_dump())
        if any(f in changed for f in DELTA_ROUTING_FIELDS):
            await self.delta.client.aclose()
            self.delta.client = DeltaClient(ENVIRONMENTS[new.delta_env][0], new.delta_api_key, new.delta_api_secret)
        if new.data_env != old.data_env or new.underlyings != old.underlyings:
            await self.feed.reconfigure(*ENVIRONMENTS[new.data_env], new.underlyings, record=new.data_env == "live")
        if self.scheduler.jobs and any(f in changed for f in SCHEDULE_FIELDS):
            self._schedule()
        # Field names only: a value may be a secret.
        self.hub.publish("SettingsChanged", f"settings changed: {', '.join(changed)}", fields=changed)
        return new

    async def test_delta(self, env: str | None = None, api_key: str = "", api_secret: str = "") -> dict[str, Any]:
        s = self._settings
        env = env if env in ENVIRONMENTS else s.delta_env
        client = DeltaClient(ENVIRONMENTS[env][0], api_key or s.delta_api_key, api_secret or s.delta_api_secret)
        try:
            balances = await client.balances()
            return {"ok": True, "env": env, "assets": [b.get("asset_symbol") for b in balances if float(b.get("balance") or 0)]}
        except BrokerError as exc:
            return {"ok": False, "env": env, "error": str(exc)}
        finally:
            await client.aclose()

    async def stop_all(self) -> dict[str, Any]:
        """The kill switch: every entry on every broker refused, manual included, until resumed — then
        every open position closed. The order matters: nothing can open while the closes run."""
        self.trading.engage_kill("stopped from the dashboard")
        closed: list[str] = []
        errors: list[str] = []
        for name in self.brokers:
            result = await self.trading.close_all("stop all from the dashboard", name)
            closed += result["closed"]
            errors += result["errors"]
        self.hub.publish("KillSwitch", f"stop all: {len(closed)} closed, {len(errors)} not closed", "warning", closed=closed, errors=errors)
        return {"closed": closed, "errors": errors, "stopped": kill_state()}

    def resume_all(self) -> dict[str, Any]:
        was = kill_state()
        set_kill("")
        if was:
            self.hub.publish("KillSwitchCleared", f"entries resumed (were stopped: {was['reason']})", "warning")
        return {"stopped": None}

    def resume_broker(self, broker: str, equity: float) -> None:
        set_halt(broker, self._settings.day_timezone, "", equity)
        self.hub.publish("RiskResumed", f"{broker} resumed for the rest of the day from equity {equity:,.2f}", broker=broker)

    # -- jobs ----------------------------------------------------------------------------------

    async def brief_job(self) -> str:
        if why := self.analyst.ready():
            return f"skipped: {why}"
        out = []
        for underlying in self._settings.underlyings:
            try:
                row = await self.analyst.brief(underlying, self.desk.regime(underlying))
                out.append(f"{underlying}: {'ok' if row['content'] else 'failed'}")
            except AppError as exc:
                out.append(f"{underlying}: {exc}")
        return "; ".join(out)

    async def accounts(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        with session() as s:
            fees_by_broker = {
                b: sum(s.exec(select(Structure.fees).where(Structure.broker == b, Structure.status == "closed")).all())
                for b in self._settings.active_brokers
            }
        for name in self._settings.active_brokers:
            b = self.brokers[name]
            if why := b.not_ready():
                out[name] = {"error": why}
                continue
            try:
                acc_dict = (await b.account()).to_dict()
                extra = acc_dict.get("extra") or {}
                if "fees_paid" not in extra or not extra["fees_paid"]:
                    extra["fees_paid"] = round(fees_by_broker.get(name, 0.0), 4)
                acc_dict["extra"] = extra
                out[name] = acc_dict
            except BrokerError as exc:
                out[name] = {"error": str(exc)}
        return out

    async def scheduled_report(self) -> str:
        return await self.daily_report() if self._settings.daily_report else "off"

    async def daily_report(self) -> str:
        s = self._settings
        text = report.build(s, await self.accounts(), self.trading.structures("open"))
        results = await self.notifier.send("Daily report", text)
        self.hub.publish("DailyReport", "daily report: " + (", ".join(f"{k} {v}" for k, v in results.items()) or "no channel enabled"))
        return str(results)

    async def push_prices(self) -> None:
        if not self.hub.clients:
            return
        prices = {}
        for u in self._settings.underlyings:
            perp = self.feed.perp(u)
            stats = perp.stats if perp else {}
            book = self.market.summary(u) or {}
            day = book.get("day") or {}
            prices[u] = {
                "spot": self.feed.spot(u), "mark": perp.mark if perp else None,
                "change_24h_pct": stats.get("change_24h_pct"), "high_24h": stats.get("high_24h"), "low_24h": stats.get("low_24h"),
                "funding_rate_pct": stats.get("funding_rate_pct"), "oi_usd": stats.get("oi_usd"),
                "bid": stats.get("bid"), "ask": stats.get("ask"),
                "atm_iv": day.get("atm_iv"), "pcr_oi": book.get("pcr_oi"), "max_pain": (book.get("nearest") or {}).get("max_pain"),
            }
        self.hub.publish("Prices", persist=False, prices=prices, at=time.time())

    async def record_chains(self) -> str:
        if not self.feed.record:
            return "not recorded: the feed is on the demo exchange"
        rows = 0
        for u in self._settings.underlyings:
            rows += await asyncio.to_thread(recorder.record, self.chain_dir, u, self.feed.quotes(u), self.feed.spot(u))
        return f"{rows} option quotes recorded"

    async def store_flow(self) -> str:
        rows = self.feed.tape.closed(time.time())
        if not self.feed.record:
            return "not stored: the feed is on the demo exchange"
        if rows:
            await asyncio.to_thread(store_flow_bars, rows)
        return f"{len(rows)} minutes stored; {self.feed.tape.rejected} bad prints left out since start"

    async def housekeeping(self) -> str:
        now = time.time()
        with session() as s:
            # Warnings and errors are kept longer than the rest: a fault is often looked for late.
            events = s.exec(delete(EventLog).where(
                col(EventLog.ts) < now - EVENT_RETENTION_DAYS * 86_400, EventLog.level == "info",
            )).rowcount or 0
            events += s.exec(delete(EventLog).where(col(EventLog.ts) < now - logstore.KEEP_DAYS * 86_400)).rowcount or 0
            briefs = s.exec(delete(AiBrief).where(col(AiBrief.ts) < now - EVENT_RETENTION_DAYS * 86_400)).rowcount
            decisions = s.exec(delete(Decision).where(col(Decision.ts) < now - DECISION_RETENTION_DAYS * 86_400)).rowcount
            s.exec(delete(SignalLog).where(col(SignalLog.ts) < now - DECISION_RETENTION_DAYS * 86_400))
            s.exec(delete(LabTrade).where(col(LabTrade.opened_at) < now - DECISION_RETENTION_DAYS * 86_400))
            s.exec(delete(OptionsHistory).where(col(OptionsHistory.ts) < now - OPTIONS_HISTORY_DAYS * 86_400))
            s.exec(delete(FlowBar).where(col(FlowBar.time) < now - FLOW_DAYS * 86_400))
            s.exec(delete(DailyBias).where(col(DailyBias.day) < now - BIAS_DAYS * 86_400))
            s.commit()
        bars = await asyncio.to_thread(self.feed.prune_bars)
        chains = await asyncio.to_thread(recorder.prune, self.chain_dir)
        db = await asyncio.to_thread(maintain)
        return (f"pruned {events} events, {briefs} briefs, {decisions} decisions, {bars} bars, {chains} chain files; "
                f"database gave back {db['freed_pages']} pages")

    async def reset_data(self) -> dict[str, int]:
        """Every record of what the desk did — structures and their legs, orders, decisions, signals,
        events, AI briefs, daily loss halts — deleted, and the paper
        account back to its starting balance. Settings, keys, the PIN and stored market history stay.
        Refused while any broker holds a structure: its legs would be orphaned, and on Delta they are
        real positions."""
        async with self.trading.lock:
            with session() as s:
                if held := s.exec(select(Structure).where(col(Structure.status).in_(HELD))).first():
                    raise Refused(f"close every position first: {held.id} on {held.broker} is {held.status}")
                deleted = {
                    model.__tablename__: s.exec(delete(model)).rowcount or 0
                    for model in (Leg, OrderRecord, Structure, Decision, SignalLog, LabTrade, EventLog, AiBrief, DayRisk)
                }
                s.commit()
            self.paper.reset()
        self.hub.publish("DataReset", f"every trade, order, decision, signal and log deleted ({sum(deleted.values())} rows); settings kept")
        return deleted

    # -- status --------------------------------------------------------------------------------

    def broker_status(self) -> list[dict[str, Any]]:
        s = self._settings
        return [
            {
                "name": name, "active": name in s.active_brokers, "ready": not b.not_ready(), "not_ready": b.not_ready(),
                "auto": s.auto_on(name), "halted": halt_reason(name, s.day_timezone), "reconcile": reconcile_reason(name),
                "real_money": name == "delta" and s.is_real_money, "env": s.delta_env if name == "delta" else "paper",
            }
            for name, b in self.brokers.items()
        ]

    def status(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "stopped": kill_state(),
            "uptime_seconds": round(time.time() - self.started_at),
            "feed": self.feed.status(),
            "jobs": self.scheduler.status(),
            "brokers": self.broker_status(),
            "ai": self.llm.status(),
            "notifications": {"enabled": self.notifier.enabled(self._settings), "channels": self.notifier.channels},
            "events": {"counts": self.hub.counts, "dashboards": self.hub.clients},
            "delta_api": self.delta.client.calls,
        }
