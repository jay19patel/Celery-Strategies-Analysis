"""Size follows a measured edge, and every fee carries India's GST."""

from __future__ import annotations

import time
from typing import Any

import pytest
from sqlmodel import select

from app.options.assess import FeeRate, leg_fee
from app.trading import edge


def test_every_fee_is_charged_with_gst() -> None:
    """Delta's product spec states 0.05% of notional; the account is charged 0.059%."""
    rate = FeeRate.with_gst(0.0005, 0.10)
    assert leg_fee(1_000.0, 1.0, 80_000.0, rate) == pytest.approx(0.0005 * 80_000 * 1.18)
    assert leg_fee(10.0, 1.0, 80_000.0, rate) == pytest.approx(0.10 * 10 * 1.18)  # the premium cap too


def test_an_edge_is_measured_only_once_there_are_enough_trades_and_its_range_says_so() -> None:
    few = edge.measure([1.0] * 10)
    assert few["verdict"] == "unproven" and few["expectancy_r"] == 1.0
    winner = edge.measure([1.0, -0.5, 0.8, 0.6] * 10)
    assert winner["verdict"] == "positive" and 0 < winner["ci_low_r"] < winner["expectancy_r"] < winner["ci_high_r"]
    assert edge.measure([-1.0, 0.3, -0.8, -0.5] * 10)["verdict"] == "negative"
    assert edge.measure([1.0, -1.0] * 20)["verdict"] == "unclear"
    assert edge.measure([1.0, -1.0] * 200)["ci_low_r"] < 0 < edge.measure([1.0, -1.0] * 200)["ci_high_r"]  # the closed form


def test_size_follows_the_measurement_and_real_money_waits_for_proof() -> None:
    assert edge.scale(edge.measure([1.0] * 5), 2.0, real_money=False) == (1.0, "")
    x, why = edge.scale(edge.measure([1.0] * 5), 2.0, real_money=True)
    assert x == 0 and "not proven on paper" in why
    assert edge.scale(edge.measure([-1.0, 0.3, -0.8, -0.5] * 10), 2.0, False)[0] == 0
    assert edge.scale(edge.measure([0.9, -1.0, 1.0, -1.0] * 10), 2.0, False)[0] == 0.5  # losing a little, unproven
    x, why = edge.scale(edge.measure([0.9, -1.0, 1.0, -1.0] * 13), 2.0, False)  # 52 trades, still losing a little
    assert x == 0 and "still losing after 52" in why
    x, _ = edge.scale(edge.measure([1.0, -0.5, 0.8, 0.6] * 10), 2.0, real_money=True)
    assert 1.0 <= x <= edge.MAX_SCALE  # proven: a quarter Kelly, capped


def test_a_record_that_has_not_lost_enough_is_never_sized_up() -> None:
    """30 far-strike credits winning pennies: the range is above zero, but the downside is unsampled."""
    pennies = edge.measure([0.003] * 30)
    assert pennies["ci_low_r"] > 0 and pennies["verdict"] == "unproven"
    assert edge.scale(pennies, 2.0, real_money=False) == (1.0, "")
    assert edge.scale(pennies, 2.0, real_money=True)[0] == 0
    few_losses = edge.measure([0.5] * 31 + [-1.0] * (edge.MIN_LOSSES - 1))
    assert few_losses["ci_low_r"] > 0 and few_losses["verdict"] == "unproven"
    assert edge.measure([0.5] * 31 + [-1.0] * edge.MIN_LOSSES)["verdict"] == "positive"


def test_the_most_violent_stretch_of_the_year_halves_the_risk() -> None:
    import math
    import random

    rng = random.Random(3)

    def closes(daily_vols: list[float]) -> list[float]:
        out = [100.0]
        for v in daily_vols:
            out.append(out[-1] * math.exp(rng.gauss(0, v / math.sqrt(365))))
        return out

    calm_then_storm = closes([0.4] * 330 + [1.6] * 35)
    x, why = edge.vol_scale(calm_then_storm)
    assert x == 0.5 and "top 20%" in why
    assert edge.vol_scale(closes([1.6] * 35 + [0.4] * 330)) == (1.0, "")  # the storm is over
    assert edge.vol_scale(closes([1.6] * 60)) == (1.0, "")  # too short a history to rank


def test_a_drawdown_from_the_peak_cuts_the_risk_but_never_stops_it() -> None:
    assert edge.drawdown(1_000.0, [50.0, 50.0]) == 0.0
    assert edge.drawdown(880.0, [100.0, 20.0, -240.0]) == pytest.approx(240 / 1_120)
    assert edge.drawdown_scale(0.05)[0] == 1.0
    assert edge.drawdown_scale(0.12)[0] == 0.5
    assert edge.drawdown_scale(0.30)[0] == 0.25


def _closed(i: int, strategy: str, pnl: float, broker: str = "paper", source: str = "auto", version: int | None = None, closed_at: float | None = None) -> None:
    from app.core.db import session
    from app.core.models import Structure

    with session() as s:
        s.add(Structure(id=f"{strategy}-{i}", broker=broker, underlying="BTC", strategy=strategy, source=source, status="closed",
                        expiry=0.0, qty=1, pnl=pnl, max_loss=10.0, take_profit_pct=0, stop_loss_pct=0, opened_at=i, closed_at=closed_at or i + 1.0,
                        strategy_version=version))
        s.commit()


def _lab(i: int, strategy: str, r: float, version: int = 1) -> None:
    from app.core.db import session
    from app.core.models import LabTrade

    with session() as s:
        s.add(LabTrade(id=f"lab-{strategy}-{version}-{i}", strategy=strategy, family="perp", underlying="BTC", direction=1, status="closed",
                       opened_at=i, closed_at=i + 1.0, r=r, version=version))
        s.commit()


LOSER = [-1.0, 0.3, -0.8, -0.5]  # -0.5R a trade


def test_a_changed_rule_is_not_sized_on_the_old_rules_record(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.strategies import registry

    monkeypatch.setattr(registry.get("trend_4h_short"), "version", 2)
    current = 2
    for i in range(40):
        _lab(i, "trend_4h_short", LOSER[i % 4], version=current - 1)  # the old rule lost
    assert env.trading.risk_scale("paper", "trend_4h_short", 10_000.0) == (1.0, "")
    for i in range(40):
        _lab(100 + i, "trend_4h_short", LOSER[i % 4], version=current)
    assert env.trading.risk_scale("paper", "trend_4h_short", 10_000.0)[0] == 0


def test_paper_sizing_reads_the_strategies_lab_record_and_the_brokers_drawdown(env: Any) -> None:
    for i in range(40):
        _lab(i, "breakout_4h_long", LOSER[i % 4])  # every signal it gave, taken or not
        _closed(i, "breakout_4h_long", [-10.0, 3.0, -8.0, -5.0][i % 4])  # what the account lost on the ones it took
    x, why = env.trading.risk_scale("paper", "breakout_4h_long", 10_000.0)
    assert x == 0 and "measured losing" in why
    assert env.trading.record("trend_4h_short")["verdict"] == "unproven"
    for i in range(5):
        _closed(100 + i, "trend_4h_short", 5.0, source="manual")  # a click is nobody's record
    assert env.trading.risk_scale("paper", "trend_4h_short", 10_000.0) == (1.0, "")
    # the 175 the closed trades lost on net, against 1,000 now: about 15% below the peak
    x, why = env.trading.risk_scale("paper", "trend_4h_short", 1_000.0)
    assert x == 0.5 and "below the equity peak" in why


def test_a_strategy_proven_only_in_the_lab_is_sized_on_paper_and_never_on_real_money(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(40):
        _lab(i, "trend_4h_short", [1.0, -0.5, 0.8, 0.6][i % 4])  # a measured edge, every signal of it in the lab
    x, why = env.trading.risk_scale("paper", "trend_4h_short", 10_000.0)
    assert x > 1 and "measured edge" in why
    monkeypatch.setattr(type(env.settings()), "is_real_money", property(lambda self: True))
    x, why = env.trading.risk_scale("delta", "trend_4h_short", 10_000.0)  # real money waits for the account's own proof
    assert x == 0 and "not proven on paper" in why


def test_losing_days_back_to_back_cool_the_account_off_and_a_day_without_trades_ends_the_streak() -> None:
    today = "2026-11-29"
    red = lambda *days: dict.fromkeys(days, -5.0)  # noqa: E731
    one_r = 5.0  # a red day lost at least a full trade's risk
    assert edge.streak_scale({}, today, one_r) == (1.0, "")
    assert edge.streak_scale({"2026-11-28": 4.0}, today, one_r)[0] == 1.0
    assert edge.streak_scale(red("2026-11-28"), today, one_r)[0] == 0.5
    assert edge.streak_scale(red("2026-11-28", "2026-11-27"), today, one_r)[0] == 0.25
    x, why = edge.streak_scale(red("2026-11-28", "2026-11-27", "2026-11-26"), today, one_r)
    assert x == 0 and "a day off" in why and "3 losing days" in why
    assert edge.streak_scale(red("2026-11-27", "2026-11-26", "2026-11-25"), today, one_r)[0] == 1.0  # yesterday had no trade: the day off is over
    assert edge.streak_scale(red("2026-11-28") | {"2026-11-27": 3.0}, today, one_r)[0] == 0.5  # a green day stops the count
    flat = {"2026-11-28": -2.0, "2026-11-27": -3.0, "2026-11-26": -4.9}  # small losses are flat days, not a streak
    assert edge.streak_scale(flat, today, one_r) == (1.0, "")


def test_a_red_day_halves_the_next_sessions_automatic_risk_and_three_keep_it_out(env: Any) -> None:
    from app.trading.risk import day_start, trading_day

    tz = env.settings().day_timezone
    noon = day_start(tz, trading_day(tz)) - 12 * 3600  # yesterday at noon
    assert env.trading.risk_scale("paper", "trend_4h_short", 10_000.0) == (1.0, "")
    _closed(9, "trend_4h_short", -10.0, closed_at=noon)  # 0.1% of 10,000: a flat day, under the 50 one trade risks
    assert env.trading.risk_scale("paper", "trend_4h_short", 10_000.0) == (1.0, "")
    _closed(0, "trend_4h_short", -60.0, closed_at=noon)  # with this the day lost 70, over one trade's risk
    x, why = env.trading.risk_scale("paper", "trend_4h_short", 10_000.0)
    assert x == 0.5 and "1 losing day" in why
    _closed(1, "trend_4h_short", -60.0, closed_at=noon - 86_400)
    _closed(2, "trend_4h_short", -60.0, closed_at=noon - 2 * 86_400)
    assert env.trading.risk_scale("paper", "trend_4h_short", 10_000.0)[0] == 0
    _closed(3, "trend_4h_short", -5.0, source="manual", broker="delta", closed_at=noon)  # another broker's day is its own
    assert env.trading.risk_scale("delta", "trend_4h_short", 10_000.0)[0] != 0


def test_the_paper_demo_shows_on_performance_and_leaves_the_accounts_sizing_and_its_real_trades_alone(env: Any) -> None:
    from app import demo
    from app.core.db import session
    from app.core.models import Leg, Structure

    _closed(0, "trend_4h_short", 5.0)  # a real trade
    _, paper = demo.seed()
    stats = env.trading.stats("paper")
    assert stats["overall"]["trades"] == paper + 1 and stats["overall"]["max_drawdown"] >= 0
    assert env.trading.risk_scale("paper", "trend_4h_short", 1_000.0 + stats["overall"]["pnl"]) == (1.0, "")  # no drawdown, no losing days
    assert env.trading.drawdown_breach("paper", 1_000.0 + stats["overall"]["pnl"]) == ""
    with session() as s:
        demo_trades = s.exec(select(Structure).where(Structure.id != "trend_4h_short-0")).all()
        pnls = [st.pnl or 0.0 for st in sorted(demo_trades, key=lambda st: st.closed_at or 0)]
    assert all((st.closed_at or 0) < time.time() - 4.5 * 86_400 for st in demo_trades)  # none in the losing-day rule's three days
    running = [sum(pnls[: i + 1]) for i in range(len(pnls))]
    assert running[-1] >= max(running) - 1e-9  # the set ends at its own high: no drawdown
    view = env.trading.structures_by_id(["demo-0"])
    assert view and view[0]["legs"] and view[0]["pnl"] == pytest.approx(view[0]["entry_cash"] + view[0]["exit_cash"] - view[0]["fees"])
    demo.clear()
    with session() as s:
        assert [st.id for st in s.exec(select(Structure)).all()] == ["trend_4h_short-0"] and not s.exec(select(Leg)).all()
