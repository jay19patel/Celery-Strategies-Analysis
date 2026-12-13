"""Why, in order: every decision the run makes is one line here, and the list goes into the report."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config import get_config


class Audit:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log(self, event: str, **fields: Any) -> None:
        self.events.append({"event": event} | fields)


def report_path() -> Path:
    """Beside the database, so the container's volume holds it and the dashboard finds it."""
    return Path(get_config().db_path).parent / "discovery" / "latest.json"


def latest(events: int = 300) -> dict[str, Any] | None:
    """The last run's verdicts and its audit trail (the newest `events` lines), or None before any run.
    The run's config is left out: this is what the dashboard shows."""
    path = report_path()
    try:
        r = json.loads(path.read_text())
        at = path.stat().st_mtime
    except (OSError, ValueError):
        return None
    keep = ("strategy", "underlyings", "params", "stage", "passed", "reason", "checks", "in_sample", "out_of_sample", "regimes_earned")
    return {
        "generated_at": at,
        "candidates": [{k: c[k] for k in keep if k in c} for c in r.get("candidates", [])],
        "supervision": r.get("supervision", {}),
        "audit": r.get("audit", [])[-events:],
        "audit_total": len(r.get("audit", [])),
    }
