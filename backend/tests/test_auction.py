"""The auction strategies, each on a context built to fire it and one built to refuse it."""

from __future__ import annotations

from typing import Any

from app.market.delta import Candle
from app.strategies.a_plus_auction import APlusAuction
from app.strategies.base import Context
from app.strategies.flow_breakout import FlowBreakout
from app.strategies.key_level_rejection import KeyLevelRejection
from app.strategies.order_block_retest import OrderBlockRetest
from app.strategies.poc_step import PocStep
from app.strategies.sweep_absorption import SweepAbsorption
from app.strategies.value_acceptance import ValueAcceptance
from app.strategies.value_area_return import ValueAreaReturn
from app.strategies.walking_bid import WalkingBid

T = 1_800_000_000
LEVELS = {"vah": 101.0, "val": 99.0, "poc": 100.0, "flip": None, "call_wall": 106.0, "put_wall": 94.0}


def bars(closes: list[float], step: int = 300) -> list[Candle]:
    return [Candle(T + i * step, c, c + 0.2, c - 0.2, c, 10.0) for i, c in enumerate(closes)]


def ctx(candles: list[Candle], **parts: Any) -> Context:
    return Context(symbol="BTCUSD", underlying="BTC", interval="5m", candles=candles, cost_pct=0.02, **parts)


def bias(**changes: Any) -> dict[str, Any]:
    return {"ready": True, "open": 100.0, "gamma": "positive", "style": "range", "label": "neutral", "levels": dict(LEVELS)} | changes


def test_value_area_return_trades_a_rejected_open_to_the_other_edge() -> None:
    c = bars([100.0] * 20 + [101.6, 100.6, 100.4], step=900)  # outside, then two closes back inside
    d = ValueAreaReturn().decide(ctx(c, bias=bias(open=102.0)))
    assert d.side == "sell" and d.target == 99.0 and d.stop > 100.8
    assert ValueAreaReturn().decide(ctx(c, bias=bias(open=102.0, gamma="negative"))).side is None
    assert ValueAreaReturn().decide(ctx(c, bias=bias(open=100.0))).side is None  # it never left value


def confirming(c: list[Candle], delta: float = 5.0) -> dict[str, Any]:
    """The tape of the bar that just closed, as the confirming bar after an event on the one before."""
    return {"ready": True, "series": [{"time": c[-1].time, "delta": delta}]}


def test_sweep_absorption_needs_both_the_sweep_and_the_absorption_at_it_and_the_bar_after_to_confirm() -> None:
    c = bars([100.0] * 29 + [100.1])  # the last bar closes up from the absorption bar before it
    event = {"kind": "absorption", "side": "bullish", "time": c[-2].time, "price": 99.0, "detail": "selling absorbed at 99"}
    flow = confirming(c) | {"events": [event]}
    swept = {"liquidity": {"sweeps": [{"direction": "low", "level": 99.1, "extreme": 99.0, "bar_time": c[-3].time}]},
             "nearby": {"above": [{"price": 102.0, "label": "pool"}]}}
    d = SweepAbsorption().decide(ctx(c, flow=flow, structure=swept))
    assert d.side == "buy" and d.stop < 99.0 and d.target == 102.0
    unswept = {"liquidity": {"sweeps": []}, "nearby": {}}
    assert SweepAbsorption().decide(ctx(c, flow=flow, structure=unswept)).side is None
    assert SweepAbsorption().decide(ctx(c, flow=confirming(c) | {"events": []}, structure=swept)).side is None
    # An absorption is not a turn: taken on its own bar, or when the next bar kept falling or sold, it waits.
    on_its_bar = confirming(c) | {"events": [event | {"time": c[-1].time}]}
    assert SweepAbsorption().decide(ctx(c, flow=on_its_bar, structure=swept)).side is None
    assert SweepAbsorption().decide(ctx(bars([100.0] * 29 + [99.6]), flow=flow, structure=swept)).side is None  # closed lower
    assert SweepAbsorption().decide(ctx(c, flow=confirming(c, delta=-5.0) | {"events": [event]}, structure=swept)).side is None  # sold


def test_a_breakout_is_followed_only_on_a_trend_day_with_the_tape_behind_it() -> None:
    c = bars([100.0] * 28 + [100.9, 101.4])
    flow = {"ready": True, "delta": 500.0, "stacked": [{"side": "buy", "low": 101.0, "high": 101.4, "levels": 3}], "divergence": None}
    d = FlowBreakout().decide(ctx(c, flow=flow, bias=bias(style="trend")))
    assert d.side == "buy" and d.stop < 101.0 and d.target == 106.0  # the call wall pays
    assert FlowBreakout().decide(ctx(c, flow=flow, bias=bias(style="range"))).side is None
    thin = flow | {"delta": -50.0}
    assert FlowBreakout().decide(ctx(c, flow=thin, bias=bias(style="trend"))).side is None


def test_each_says_why_it_waits_without_a_tape_or_a_bias() -> None:
    c = bars([100.0] * 30)
    assert "tape" in (SweepAbsorption().decide(ctx(c, flow={"ready": False, "note": "needs 21 bars of 5m tape"})).reason)
    assert ValueAreaReturn().decide(ctx(c, bias={"ready": False, "note": "needs yesterday"})).reason == "needs yesterday"


def test_a_stop_inside_the_costs_is_refused() -> None:
    """11 Nov: a flow breakout short with its stop 0.07% away, under one round trip of fees, stopped in seconds."""
    from app.strategies._auction import trade

    c = bars([73_400.0] * 29 + [73_344.5])
    tight = trade(Context("BTCUSD", "BTC", "5m", c, cost_pct=0.13), -1, 73_394.5, 71_600.0, "broke down", 1.5)
    assert tight.side is None and "inside the 0.39%" in tight.reason
    wide = trade(Context("BTCUSD", "BTC", "5m", c, cost_pct=0.13), -1, 73_700.0, 71_600.0, "broke down", 1.5)
    assert wide.side == "sell"


def test_a_key_level_rejection_needs_the_level_and_the_tape_behind_it() -> None:
    c = [*bars([101.0] * 29), Candle(T + 29 * 300, 100.6, 100.8, 99.9, 100.7, 10.0)]  # dips to 99.9, closes back up
    structure = {"atr": 2.0, "profile": {"session": {"lvn": [100.0]}, "tpo": {"single_prints": [100.1]}},
                 "nearby": {"above": [{"price": 104.0, "label": "pool"}]}}
    outlier = {"price": 100.0, "delta": 40.0, "side": "buy"}
    flow = {"ready": True, "events": [], "profile": {"outliers": [outlier]}, "series": [{"time": c[-1].time, "delta": 5.0}]}
    d = KeyLevelRejection().decide(ctx(c, flow=flow, structure=structure))
    assert d.side == "buy" and d.stop < 99.9 and d.target == 104.0
    selling = flow | {"series": [{"time": c[-1].time, "delta": -5.0}]}
    assert "not behind" in KeyLevelRejection().decide(ctx(c, flow=selling, structure=structure)).reason
    no_lvn = structure | {"profile": {"tpo": {"single_prints": [100.1]}}}
    assert KeyLevelRejection().decide(ctx(c, flow=flow, structure=no_lvn)).side is None


def test_a_plus_needs_the_pattern_at_yesterdays_value_edge_and_an_oi_wall_together() -> None:
    c = bars([99.3] * 29 + [99.32])
    event = {"kind": "absorption", "side": "bullish", "time": c[-2].time, "price": 99.0, "detail": "selling absorbed at 99"}
    flow = confirming(c) | {"events": [event]}
    d = APlusAuction().decide(ctx(c, flow=flow, bias=bias(levels=LEVELS | {"put_wall": 99.1})))
    assert d.side == "buy" and d.stop < 99.0 and d.target == 100.0
    assert "OI wall" in APlusAuction().decide(ctx(c, flow=flow, bias=bias())).reason  # VAL, but the wall is at 94


def test_an_order_block_is_retested_only_as_one_of_the_three_setups() -> None:
    c = [*bars([101.0] * 29, step=900), Candle(T + 29 * 900, 101.0, 101.3, 100.4, 101.2, 10.0)]
    ob = {"kind": "ob", "direction": "bull", "low": 100.0, "high": 100.5, "created_at": T, "first_touch_at": c[-1].time, "cause": "bos"}
    fvg = {"kind": "fvg", "direction": "bull", "low": 100.5, "high": 100.9, "created_at": T + 900, "first_touch_at": c[-1].time}
    sweep = {"direction": "low", "level": 100.1, "extreme": 100.0, "bar_time": T}

    def structure(zones: list, sweeps: list) -> dict:
        return {"zones": {"zones": zones}, "liquidity": {"sweeps": sweeps}, "nearby": {"above": [{"price": 104.0, "label": "pool"}]}}

    assert OrderBlockRetest().decide(ctx(c, structure=structure([ob], []))).side is None  # a plain OB
    for s, why in ((structure([ob | {"cause": "choch"}], []), "CHoCH"), (structure([ob], [sweep]), "liquidity grab"),
                   (structure([ob, fvg], []), "FVG")):
        d = OrderBlockRetest().decide(ctx(c, structure=s))
        assert d.side == "buy" and why in d.reason and d.stop < 100.0 and d.target == 104.0
    lost = [*c[:-1], Candle(c[-1].time, 101.0, 101.3, 100.2, 100.3, 10.0)]  # closed back inside the block
    assert OrderBlockRetest().decide(ctx(lost, structure=structure([ob | {"cause": "choch"}], []))).side is None


def acceptance(side: int = 1, hold: int = 6, volume: float = 20.0, pulled: bool = False, delta: float = 5.0) -> tuple[list[Candle], dict[str, Any]]:
    """Quiet bars inside value, a breakout and `hold - 1` bars held beyond it (VAH 101, or VAL 99 mirrored),
    then the bar that pulls back to the edge and closes beyond it."""
    flip = lambda p: p if side > 0 else 200.0 - p  # noqa: E731
    rows = [(100.0, 100.3, 99.7, 100.0, 10.0)] * (47 - hold)  # 48 bars in all
    rows += [(100.5, 101.9, 100.5, 101.8, volume)]  # the breakout bar crosses the edge from inside
    rows += [(102.0, 102.3, 101.6, 102.0, volume)] * (hold - 1)
    if pulled:
        rows[-2] = (102.0, 102.1, 101.1, 101.9, volume)  # an earlier touch of the edge
    rows += [(101.9, 102.0, 101.1, 101.7, 15.0)]
    c = [Candle(T + i * 300, flip(o), max(flip(h), flip(lo)), min(flip(h), flip(lo)), flip(cl), v) for i, (o, h, lo, cl, v) in enumerate(rows)]
    return c, {"ready": True, "series": [{"time": c[-1].time, "delta": side * delta}]}


def test_value_acceptance_buys_the_first_defended_pullback_to_an_edge_the_market_accepted() -> None:
    c, flow = acceptance()
    structure = {"nearby": {"above": [{"price": 106.0, "label": "wall"}]}}
    d = ValueAcceptance().decide(ctx(c, flow=flow, bias=bias(), structure=structure))
    assert d.side == "buy" and d.stop < 101.0 and d.target == 106.0 and "accepted above yesterday's VAH" in d.reason
    c, flow = acceptance(side=-1)
    d = ValueAcceptance().decide(ctx(c, flow=flow, bias=bias(), structure={}))
    assert d.side == "sell" and d.stop > 99.0 and "accepted below yesterday's VAL" in d.reason


def test_value_acceptance_refuses_a_break_that_was_not_held_not_backed_by_volume_or_not_a_first_pullback() -> None:
    for kwargs, why in (
        ({"hold": 3}, "no close beyond"),  # 15 minutes is not acceptance
        ({"volume": 8.0}, "no more volume"),
        ({"pulled": True}, "already happened"),
        ({"delta": -5.0}, "not defended"),
    ):
        c, flow = acceptance(**kwargs)
        d = ValueAcceptance().decide(ctx(c, flow=flow, bias=bias()))
        assert d.side is None and why in d.reason, (kwargs, d.reason)
    c, flow = acceptance()
    assert ValueAcceptance().decide(ctx(c, flow={"ready": False, "note": "no tape"}, bias=bias())).reason == "no tape"
    behind = {"ready": True, "series": [{"time": c[-1].time - 300, "delta": 5.0}]}
    assert "tape" in ValueAcceptance().decide(ctx(c, flow=behind, bias=bias())).reason


def walking(side: int = 1, delta: float = -30.0, climb: bool = True, close: float = 103.5, trigger_delta: float = 25.0) -> tuple[list[Candle], dict[str, Any]]:
    """Four bars whose closes and dips all rise (100.6, 101.2, ...) on red delta, then a bar over the walk's high; side -1 mirrors it."""
    flip = lambda p: p if side > 0 else 200.0 - p  # noqa: E731
    walk = [(100.0 + 0.6 * i, 100.0 + 0.6 * i + 0.9, 99.8 + 0.6 * i, 100.0 + 0.6 * i + 0.6) for i in range(4)]
    if not climb:
        walk[2] = (walk[2][0], walk[2][1], walk[1][2] - 0.2, walk[2][3])  # a dip lower than the one before
    rows = [(*w, delta) for w in walk] + [(102.4, 103.8, 102.4, close, trigger_delta)]
    tape = [{"time": T + i * 300, "open": flip(o), "high": max(flip(h), flip(lo)), "low": min(flip(h), flip(lo)), "close": flip(c),
             "delta": side * d, "levels": [[flip(c), 40.0 if d > 0 else 10.0, 10.0 if d > 0 else 40.0]]} for i, (o, h, lo, c, d) in enumerate(rows)]
    candles = [Candle(b["time"], b["open"], b["high"], b["low"], b["close"], 50.0) for b in [tape[0]] * 25 + tape]
    candles = [Candle(T + (i - 25) * 300, x.open, x.high, x.low, x.close, 50.0) for i, x in enumerate(candles)]
    return candles, {"ready": True, "footprint": tape}


def test_a_walking_bid_is_bought_on_the_close_over_its_high_with_the_stop_under_the_last_dip() -> None:
    c, flow = walking()
    d = WalkingBid().decide(ctx(c, flow=flow, structure={"nearby": {"above": [{"price": 108.0, "label": "pool"}]}}))
    assert d.side == "buy" and d.stop < 101.6 and d.target == 108.0 and "sellers hit 4 bars running" in d.reason
    c, flow = walking(side=-1)
    d = WalkingBid().decide(ctx(c, flow=flow, structure={}))
    assert d.side == "sell" and d.stop > 98.4 and "buyers hit 4 bars running" in d.reason


def test_a_walking_bid_waits_for_the_break_and_refuses_a_climb_that_was_not_one() -> None:
    c, flow = walking(close=102.4)  # not over the walk's high yet
    d = WalkingBid().decide(ctx(c, flow=flow))
    assert d.side is None and "waiting for a close over" in d.reason
    for kwargs in ({"trigger_delta": -5.0}, {"climb": False}, {"delta": 5.0}):  # the break on selling; a lower dip; a green tape
        c, flow = walking(**kwargs)
        assert WalkingBid().decide(ctx(c, flow=flow)).side is None, kwargs
    c, flow = walking()
    assert "tape" in WalkingBid().decide(ctx(c[:-1], flow=flow)).reason  # the tape is on a bar that is not the one that closed


def stepping(side: int = 1, pocs: tuple[float, ...] = (100.0, 100.5, 101.0, 101.0), low: float = 100.9, delta: float = 5.0) -> tuple[list[Candle], dict[str, Any], dict[str, Any]]:
    """Price ran to 103 and came back to the newest POC step (101.0) while the POC stepped up; side -1 mirrors it."""
    flip = lambda p: p if side > 0 else 200.0 - p  # noqa: E731
    rows = [(101.0, 101.3, 100.8, 101.0)] * 14 + [(102.0, 103.0, 101.8, 102.6)] * 4 + [(102.4, 102.6, 101.6, 101.8), (101.8, 101.9, 101.2, 101.4), (101.4, 101.9, low, 101.4)]
    c = [Candle(T + i * 300, flip(o), max(flip(h), flip(lo)), min(flip(h), flip(lo)), flip(cl), 10.0) for i, (o, h, lo, cl) in enumerate(rows)]
    structure = {"atr": 1.0, "profile": {"poc_path": [[T + i * 1800, flip(p)] for i, p in enumerate(pocs)]}}
    return c, {"ready": True, "series": [{"time": c[-1].time, "delta": side * delta}]}, structure


def test_a_stepping_poc_is_bought_on_the_defended_pullback_and_never_chased() -> None:
    c, flow, structure = stepping()
    d = PocStep().decide(ctx(c, flow=flow, structure=structure))
    assert d.side == "buy" and d.stop < 100.9 and "stepped up" in d.reason
    c, flow, structure = stepping(side=-1)
    assert PocStep().decide(ctx(c, flow=flow, structure=structure)).side == "sell"


def test_a_poc_step_refuses_a_poc_that_is_not_stepping_a_pullback_that_is_not_there_and_a_tape_that_does_not_defend() -> None:
    c, flow, structure = stepping(pocs=(100.0, 100.1, 100.0, 100.1))
    assert "not stepping" in PocStep().decide(ctx(c, flow=flow, structure=structure)).reason  # the profile redrawn, not value moving
    c, flow, structure = stepping(pocs=(100.0, 100.5, 101.0, 100.5))
    assert PocStep().decide(ctx(c, flow=flow, structure=structure)).side is None  # the newest step is not the furthest
    c, flow, structure = stepping(low=101.6)
    d = PocStep().decide(ctx(c, flow=flow, structure=structure))
    assert d.side is None and "waiting for a pullback" in d.reason  # a high is not bought: it must come back to the step
    c, flow, structure = stepping(delta=-5.0)
    assert "not defended" in PocStep().decide(ctx(c, flow=flow, structure=structure)).reason
    assert "has not developed" in PocStep().decide(ctx(c, flow=flow, structure={"atr": 1.0, "profile": {"poc_path": [[T, 100.0]]}})).reason
