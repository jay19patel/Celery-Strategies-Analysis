"""The strategy lab: every signal each strategy gave, traded on its own (`trading.lab`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.api.deps import EngineDep
from app.trading import edge
from app.trading.lab import Lab

router = APIRouter(tags=["lab"])


@router.get("/lab")
def lab(engine: EngineDep, days: float = Query(30, ge=1, le=90)) -> dict[str, Any]:
    return Lab.stats(engine.settings().paper_starting_balance, days)


@router.get("/lab/{strategy}")
def lab_strategy(strategy: str, engine: EngineDep, days: float = Query(30, ge=1, le=90)) -> dict[str, Any]:
    s = engine.settings()
    scale, why = edge.scale(engine.trading.record(strategy), s.risk_per_trade_pct, False)
    return Lab.detail(strategy, s.paper_starting_balance, days) | {"sizing": {"scale": scale, "why": why}}
