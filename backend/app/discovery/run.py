"""Find, validate and stage strategies, offline, and replay what passed through the supervisor.

    1. regimes   daily bars labelled point in time
    2. search    each space's few candidates on the in-sample bars only, best by R among those with enough trades
    3. gate      the chosen one on the held-out bars: costs, 2x stress, outliers, risk, deflated Sharpe
    4. stage     a pass is VALIDATED and starts on PAPER_LIVE; its regimes are those the in-sample trades earned
    5. replay    the held-out trades again in time order through the supervisor: sizes, pauses, breakers

It writes a report and touches nothing else: no broker, no settings, no database rows.

    cd backend && ../.venv/bin/python -m app.discovery.run --data-dir "<dir of BTCUSDT_4h_*.csv ...>"
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.backtest.perp import max_drawdown, monte_carlo, summary
from app.discovery import data, gate, regime, search
from app.discovery.config import DiscoveryConfig, Space
from app.discovery.search import Tagged
from app.discovery.supervisor import Supervisor
from app.discovery.telemetry import Audit, report_path
from app.market import resample

Bars = dict[str, list[dict[str, Any]]]


def _rs(tagged: list[Tagged]) -> list[float]:
    return [t.r for t, _ in tagged]


def _daily(rows: list[dict[str, Any]], interval: str) -> list[dict[str, Any]]:
    return rows if interval == "1d" else resample.fold(rows, interval, "1d")


def by_regime(tagged: list[Tagged], labels: dict[str, dict[int, str]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[float]] = defaultdict(list)
    for t, u in tagged:
        groups[regime.at_entry(labels[u], t.opened)].append(t.r)
    return {k: {"trades": len(v), "expectancy_r": round(sum(v) / len(v), 3)} for k, v in sorted(groups.items())}


def discover(cfg: DiscoveryConfig, load: Any, audit: Audit) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The report rows, one per space, and what the supervisor did with the ones that passed."""
    trials = cfg.extra_trials + sum(len(search.candidates(s)) for s in cfg.spaces)
    audit.log("run", seed=cfg.seed, trials=trials, why="every candidate of every space counts against the deflated Sharpe")
    sup = Supervisor(cfg.supervision, audit)
    rows, replays = [], []
    for space in cfg.spaces:
        row, replay = _one(cfg, space, load, trials, audit)
        rows.append(row)
        if replay:
            sup.add(space.strategy, frozenset(replay["regimes"]), replay["drawdown_r"])
            replays.append(replay)
    return rows, _replay(sup, replays)


def _one(cfg: DiscoveryConfig, space: Space, load: Any, trials: int, audit: Audit) -> tuple[dict[str, Any], dict[str, Any] | None]:
    cands = search.candidates(space)
    first = search.make(space, cands[0])
    bars: Bars = {u: load(u, first.interval) for u in space.underlyings}
    labels = {u: regime.label(_daily(rows, first.interval), cfg.regimes) for u, rows in bars.items()}
    embargo = max(search.make(space, p).max_hold_hours for p in cands) + search.interval_seconds(space, cands[0]) / 3600
    sp = search.split(bars, cfg.holdout_share, embargo, first.lookback)
    head = {"strategy": space.strategy, "underlyings": space.underlyings, "candidates": len(cands), "cut": sp.cut}

    scored = [(p, search.trades(space, p, sp.insample, cfg.costs)) for p in cands]
    eligible = [(p, t) for p, t in scored if len(t) >= cfg.gate.min_is_trades]
    if not eligible:
        audit.log("rejected", strategy=space.strategy, why=f"no candidate has {cfg.gate.min_is_trades} in-sample trades")
        return head | {"stage": "CANDIDATE", "passed": False, "reason": "too few in-sample trades"}, None
    mean_r = lambda t: sum(_rs(t)) / len(t)  # noqa: E731
    params, is_trades = max(eligible, key=lambda e: mean_r(e[1]))
    share = sum(mean_r(t) > 0 for _, t in eligible) / len(eligible)
    audit.log("generated", strategy=space.strategy, params=params, in_sample_r=round(mean_r(is_trades), 3), trades=len(is_trades),
              profitable_neighbours=round(share, 3), why=f"best of {len(eligible)} eligible by in-sample R; the held-out bars were not read")

    oos = search.trades(space, params, sp.oos, cfg.costs)
    stressed = search.trades(space, params, sp.oos, cfg.costs, stress=True)
    every = sorted(is_trades + oos, key=lambda x: x[0].opened)
    checks = gate.evaluate(cfg.gate, is_rs=_rs(is_trades), oos=[t for t, _ in oos], stressed_rs=_rs(stressed),
                           every=[t for t, _ in every], profitable_share=share, trials=trials)
    failed = [c for c in checks if not c["passed"]]
    passed = not failed
    earned = {k for k, v in by_regime(is_trades, labels).items()
              if v["trades"] >= cfg.supervision.min_regime_trades and v["expectancy_r"] > 0 and k != "unknown"}
    audit.log("validated" if passed else "rejected", strategy=space.strategy, params=params,
              failed=[f"{c['name']} {c['value']} vs {c['kind']} {c['limit']}" for c in failed])
    row = head | {
        "params": params, "stage": "VALIDATED" if passed else "CANDIDATE", "passed": passed, "checks": checks,
        "in_sample": summary([t for t, _ in is_trades]), "out_of_sample": summary([t for t, _ in oos]),
        "monte_carlo_oos": monte_carlo([t for t, _ in oos], seed=cfg.seed),
        "regimes_in_sample": by_regime(is_trades, labels), "regimes_out_of_sample": by_regime(oos, labels),
        "regimes_earned": sorted(earned),
    }
    if not passed:
        return row, None
    dd = max(1.0, max(max_drawdown(_rs(oos)), max_drawdown(_rs(is_trades))))
    return row, {"name": space.strategy, "regimes": earned, "drawdown_r": dd, "trades": oos, "labels": labels}


def _replay(sup: Supervisor, replays: list[dict[str, Any]]) -> dict[str, Any]:
    """Held-out trades in time order: a decision when each opens (sized by what is known then), the
    evidence only when it closes."""
    events = [(t.opened, 1, r["name"], t, u, r["labels"]) for r in replays for t, u in r["trades"]]
    events += [(t.closed, 0, r["name"], t, u, r["labels"]) for r in replays for t, u in r["trades"]]
    events.sort(key=lambda e: (e[0], e[1]))  # a close at the same instant is known before the next open
    taken: dict[int, float] = {}
    skipped: dict[str, int] = defaultdict(int)
    open_now = 0
    for at, kind, name, t, u, labels in events:
        day = datetime.fromtimestamp(at, UTC).date().isoformat()
        if kind == 1:
            reg = regime.at_entry(labels[u], t.opened)
            scale, why = sup.size(name, reg, day, open_now)
            if scale <= 0:
                skipped[f"{name}: {why}"] += 1
                continue
            taken[id(t)] = scale
            open_now += 1
            sup.audit.log("entry", strategy=name, underlying=u, at=at, regime=reg, scale=scale, why=why or "regime and risk checks passed")
        elif id(t) in taken:
            open_now -= 1
            sup.record(name, t.r, taken.pop(id(t)), day)
            sup.audit.log("exit", strategy=name, underlying=u, at=at, r=round(t.r, 3), reason=t.reason)
    return {
        "strategies": {n: {"stage": b.stage, "trades": len(b.rs), "equity_r": round(b.equity, 2), "pauses": b.pauses,
                           "waiting_for_a_person": b.waiting} for n, b in sup.books.items()},
        "skipped": dict(skipped),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", type=Path, default=None, help="Binance CSVs; default: the bars this database stores")
    parser.add_argument("--config", type=Path, default=None, help="JSON overriding DiscoveryConfig fields")
    parser.add_argument("--out", type=Path, default=report_path(), help="default: beside the database, where the dashboard reads it")
    args = parser.parse_args()

    cfg = DiscoveryConfig.model_validate(json.loads(args.config.read_text()) if args.config else {})
    if args.data_dir:
        def load(u: str, interval: str) -> list[dict[str, Any]]:
            return data.load(args.data_dir, u, interval)
    else:
        from app.backtest.perp import stored_bars
        from app.config import get_config
        from app.core.db import init_db

        init_db(get_config().db_path)

        def load(u: str, interval: str) -> list[dict[str, Any]]:
            return stored_bars(u, interval)

    audit = Audit()
    rows, supervision = discover(cfg, load, audit)
    report = {"config": cfg.model_dump(), "candidates": rows, "supervision": supervision, "audit": audit.events}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str))
    for r in rows:
        failed = [c["name"] for c in r.get("checks", []) if not c["passed"]]
        why = f" — failed: {', '.join(failed)}" if failed else f" — {r['reason']}" if "reason" in r else ""
        print(f"{r['strategy']:<20} {r['stage']:<10}{why}")
    print(json.dumps(supervision["strategies"], indent=2, default=str))
    print(f"report: {args.out}")


if __name__ == "__main__":
    main()
