"""The strategy lab: every signal each strategy gave, traded on its own (`trading.lab`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.trading.lab import Lab

router = APIRouter(tags=["lab"])


@router.get("/lab")
def lab(days: float = Query(30, ge=1, le=90)) -> dict[str, Any]:
    return Lab.stats(days)
