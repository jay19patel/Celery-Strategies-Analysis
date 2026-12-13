"""What a validated strategy is allowed to do, and when that stops. It decides a size, never an
order: it holds no broker and writes no setting, so a stage past PAPER_LIVE is a recommendation a
person acts on with the strategy's own `live` switch unless `live_enabled` says otherwise.

    CANDIDATE -> VALIDATED (the gate) -> PAPER_LIVE -> LIVE_SMALL -> LIVE_SCALED
                                                  \\-> DEPRECATED (a measured loss, or paused too often)

Evidence is `trading.edge.measure`, the same range the engine sizes on, so paper here and paper
there are read the same way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum

from app.discovery.config import Supervision
from app.discovery.telemetry import Audit
from app.trading import edge


class Stage(StrEnum):
    CANDIDATE = "CANDIDATE"
    VALIDATED = "VALIDATED"
    PAPER_LIVE = "PAPER_LIVE"
    LIVE_SMALL = "LIVE_SMALL"
    LIVE_SCALED = "LIVE_SCALED"
    DEPRECATED = "DEPRECATED"


@dataclass
class Book:
    stage: Stage
    regimes: frozenset[str]  # the regimes it earned; empty means it earned none apart, so all
    backtest_drawdown_r: float
    rs: list[float] = field(default_factory=list)
    equity: float = 0.0
    peak: float = 0.0
    losses_in_a_row: int = 0
    pauses: int = 0
    paused_until: str = ""
    waiting: Stage | None = None  # the next stage it has earned and a person has not granted


class Supervisor:
    def __init__(self, cfg: Supervision, audit: Audit) -> None:
        self.cfg, self.audit = cfg, audit
        self.books: dict[str, Book] = {}
        self.day_r: dict[str, float] = {}  # the book's R by day, scaled by what was risked

    def add(self, name: str, regimes: frozenset[str], backtest_drawdown_r: float) -> None:
        """A strategy the gate passed: paper first, always."""
        self.books[name] = Book(Stage.PAPER_LIVE, regimes, backtest_drawdown_r)
        self.audit.log("stage", strategy=name, to=Stage.PAPER_LIVE, why="passed the validation gate; paper only until measured")

    def size(self, name: str, regime: str, day: str, open_now: int) -> tuple[float, str]:
        """The multiple of the configured risk for a trade decided now, and why it is 0 when it is."""
        b, c = self.books[name], self.cfg
        if b.stage is Stage.DEPRECATED:
            return 0.0, "deprecated"
        if day < b.paused_until:
            return 0.0, f"paused until {b.paused_until}"
        if b.regimes and regime not in b.regimes:
            return 0.0, f"{regime} is not a regime it earned"
        if self.day_r.get(day, 0.0) <= -c.daily_loss_r:
            return 0.0, f"the book lost {c.daily_loss_r:g}R today"
        if open_now >= c.max_open:
            return 0.0, f"{open_now} positions already open"
        scale = {Stage.PAPER_LIVE: 1.0, Stage.LIVE_SMALL: c.small_scale, Stage.LIVE_SCALED: c.scaled_scale}[b.stage]
        return (scale * c.high_vol_throttle, "high volatility") if regime == "high_vol" else (scale, "")

    def record(self, name: str, r: float, scale: float, day: str) -> None:
        """A closed trade: `r` as the strategy measured it, `scale` as risked."""
        b, c = self.books[name], self.cfg
        if b.stage is Stage.DEPRECATED:
            return
        b.rs.append(r)
        b.equity += r * scale
        b.peak = max(b.peak, b.equity)
        b.losses_in_a_row = b.losses_in_a_row + 1 if r < 0 else 0
        self.day_r[day] = self.day_r.get(day, 0.0) + r * scale
        drawdown = b.peak - b.equity
        limit = max(c.min_drawdown_r, c.drawdown_multiple * b.backtest_drawdown_r)
        if drawdown > limit or b.losses_in_a_row >= c.loss_streak:
            why = f"drawdown {drawdown:.1f}R past {limit:.1f}R" if drawdown > limit else f"{b.losses_in_a_row} losses in a row"
            self._pause(name, b, day, why)
        m = edge.measure(b.rs) if len(b.rs) >= edge.MIN_TRADES else None
        if m and m["verdict"] == "negative":
            self._stage(name, b, Stage.DEPRECATED, f"measured losing, {m['expectancy_r']:+.2f}R over {m['trades_r']} trades")
        elif m and m["verdict"] == "positive":
            nxt = {Stage.PAPER_LIVE: (Stage.LIVE_SMALL, c.promote_trades), Stage.LIVE_SMALL: (Stage.LIVE_SCALED, c.scale_trades)}.get(b.stage)
            if nxt and len(b.rs) >= nxt[1]:
                why = f"measured edge {m['ci_low_r']:+.2f}R..{m['ci_high_r']:+.2f}R over {m['trades_r']} trades"
                if c.live_enabled:
                    self._stage(name, b, nxt[0], why)
                elif b.waiting != nxt[0]:
                    b.waiting = nxt[0]
                    self.audit.log("recommend", strategy=name, to=nxt[0], why=why + "; live_enabled is off, a person decides")

    def _pause(self, name: str, b: Book, day: str, why: str) -> None:
        b.pauses += 1
        b.losses_in_a_row, b.peak = 0, b.equity  # the same breach must not fire again on the next trade
        if b.pauses > self.cfg.max_pauses:
            self._stage(name, b, Stage.DEPRECATED, f"{why}; paused {b.pauses} times")
            return
        b.paused_until = (date.fromisoformat(day) + timedelta(days=self.cfg.pause_days)).isoformat()
        self.audit.log("pause", strategy=name, until=b.paused_until, why=why)

    def _stage(self, name: str, b: Book, to: Stage, why: str) -> None:
        if b.stage is not to:
            self.audit.log("stage", strategy=name, frm=b.stage, to=to, why=why)
            b.stage = to
