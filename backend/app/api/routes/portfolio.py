"""Accounts, results and a trading day."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import EngineDep
from app.errors import NotFound
from app.trading.risk import day_record, kill_state, trading_day

router = APIRouter(prefix="/portfolio", tags=["portfolio"])


class Resume(BaseModel):
    broker: str


@router.get("/accounts")
async def accounts(engine: EngineDep) -> dict[str, Any]:
    """Each active broker's account, its status, and its trading day: the equity it started at
    (what the daily loss limit measures from) and why it halted, if it did."""
    tz = engine.settings().day_timezone
    today = {}
    for name in engine.settings().active_brokers:
        row = day_record(name, tz)
        today[name] = {"day": trading_day(tz), "start_equity": row.start_equity if row else None, "halted": row.halted if row else ""}
    return {"accounts": await engine.accounts(), "brokers": engine.broker_status(), "today": today, "stopped": kill_state()}


@router.get("/stats")
def stats(engine: EngineDep, broker: str = "") -> dict[str, Any]:
    return engine.trading.stats(broker)


@router.post("/paper/reset")
async def paper_reset(engine: EngineDep) -> dict[str, Any]:
    engine.paper.reset()
    engine.hub.publish("PaperReset", "paper account reset")
    return (await engine.paper.account()).to_dict()


@router.post("/resume")
async def resume(body: Resume, engine: EngineDep) -> dict[str, Any]:
    """Lift today's loss halt on one broker; its day restarts from the current equity."""
    if body.broker not in engine.brokers:
        raise NotFound(f"unknown broker {body.broker!r}")
    account = await engine.brokers[body.broker].account()
    engine.resume_broker(body.broker, account.equity)
    return {"brokers": engine.broker_status()}
