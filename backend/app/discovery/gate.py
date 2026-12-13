"""The anti-overfitting gate: a candidate is validated only if every check passes. Each check is
one number against one limit, kept in the report so a rejection says which and by how much."""

from __future__ import annotations

import math
from typing import Any

from app.backtest.perp import Trade, deflated_sharpe, max_drawdown, sharpe, walk_forward
from app.discovery.config import Gate


def _check(name: str, value: float | None, limit: float, kind: str) -> dict[str, Any]:
    ok = value is not None and (value >= limit if kind == "min" else value <= limit)
    return {"name": name, "value": None if value is None else round(value, 4), "limit": limit, "kind": kind, "passed": ok}


def profit_factor(rs: list[float]) -> float | None:
    wins, losses = sum(r for r in rs if r > 0), -sum(r for r in rs if r <= 0)
    return min(99.0, wins / losses) if losses > 0 else (99.0 if wins > 0 else None)


def sortino(rs: list[float]) -> float | None:
    down = math.sqrt(sum(min(r, 0.0) ** 2 for r in rs) / len(rs)) if rs else 0.0
    return sum(rs) / len(rs) / down if down > 0 else None


def cvar_loss(rs: list[float], tail: float = 0.05) -> float | None:
    """How many R the worst `tail` of trades lose on average, as a positive number."""
    if not rs:
        return None
    k = max(1, math.ceil(tail * len(rs)))
    return -sum(sorted(rs)[:k]) / k


def outlier_share(rs: list[float], k: int) -> float | None:
    gross = sum(r for r in rs if r > 0)
    return sum(sorted(rs, reverse=True)[:k]) / gross if gross > 0 else None


def evaluate(
    cfg: Gate, *, is_rs: list[float], oos: list[Trade], stressed_rs: list[float], every: list[Trade],
    profitable_share: float, trials: int,
) -> list[dict[str, Any]]:
    """`oos` is what the search never saw; `every` is the in-sample and out-of-sample trades of the
    chosen candidate in time order, for the stretches-of-time check."""
    rs = [t.r for t in oos]
    mean = sum(rs) / len(rs) if rs else None
    is_mean = sum(is_rs) / len(is_rs) if is_rs else None
    stressed = sum(stressed_rs) / len(stressed_rs) if stressed_rs else None
    kept = sorted(rs, reverse=True)[cfg.outlier_trades:]
    folds = walk_forward(every)
    positive = sum(1 for f in folds if f["trades"] and f["total_pct"] > 0)
    return [
        _check("oos_trades", len(rs), cfg.min_oos_trades, "min"),
        _check("oos_expectancy_r", mean, cfg.min_oos_expectancy_r, "min"),
        _check("oos_share_of_is", None if not mean or not is_mean or is_mean <= 0 else mean / is_mean, cfg.min_oos_share_of_is, "min"),
        _check("stress_expectancy_r", stressed, cfg.min_stress_expectancy_r, "min"),
        _check("profit_factor", profit_factor(rs), cfg.min_profit_factor, "min"),
        _check("sharpe_per_trade", sharpe(rs) if rs else None, cfg.min_sharpe, "min"),
        _check("sortino_per_trade", sortino(rs), cfg.min_sortino, "min"),
        _check("max_drawdown_r", max_drawdown(rs), cfg.max_drawdown_r, "max"),
        _check("cvar_loss_r", cvar_loss(rs), cfg.max_cvar_loss_r, "max"),
        _check("r_without_best_trades", sum(kept) if kept else None, 1e-9, "min"),
        _check("best_trades_share_of_profit", outlier_share(rs, cfg.outlier_trades), cfg.max_outlier_share, "max"),
        _check("positive_folds_of_4", positive, cfg.min_positive_folds, "min"),
        _check("profitable_neighbours", profitable_share, cfg.min_profitable_neighbours, "min"),
        _check("deflated_sharpe", deflated_sharpe(rs, trials), cfg.min_deflated_sharpe, "min"),
    ]
