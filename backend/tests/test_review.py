"""The review reads back how trades left and what held each option strategy back."""

from __future__ import annotations

import time

from app.core.db import session
from app.core.models import Decision, Structure, TradeCandle
from app.review import option_cycles, trades


def closed(sid: str, reason: str, pnl: float) -> Structure:
    now = time.time()
    return Structure(id=sid, broker="paper", underlying="ETH", strategy="ema_9_15", source="auto", status="closed", expiry=now,
                     qty=1, pnl=pnl, fees=1.0, max_loss=4.0, take_profit_pct=0.0, stop_loss_pct=0.0, opened_at=now - 600,
                     closed_at=now, close_reason=reason)


def test_trades_are_grouped_by_how_they_left_with_the_best_their_track_showed() -> None:
    with session() as s:
        s.add(closed("a", "trailing stop: mark 1,455 reached the stop trailed to 1,454", -0.08))
        s.add(closed("b", "stop loss: mark 1,369 reached the strategy's stop 1,369", -4.0))
        s.add(TradeCandle(structure_id="a", t=0, open=1, high=1, low=1, close=1, pnl=0, pnl_high=3.6, pnl_high_at=0, pnl_low=0, pnl_low_at=0))
        s.add(Decision(ts=time.time(), underlying="BTC", action="skip", candidates=[
            {"strategy": "iron_condor", "status": "score 52 under 60"}, {"strategy": "bear_call_spread", "status": "candidate"}]))
        s.commit()
    rows = {r["exit"]: r for r in trades(0)}
    assert rows["trail"]["mean_r"] == -0.02 and rows["trail"]["best_r"] == 0.9  # it had shown +0.9R before it gave it back
    assert rows["stop"]["mean_r"] == -1.0 and rows["stop"]["fees"] == 1.0
    seen = option_cycles(0)
    assert seen["iron_condor"]["score under the bar"] == 1 and seen["bear_call_spread"]["candidate"] == 1
