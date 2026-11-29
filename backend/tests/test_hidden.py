"""The hidden buyer under red delta: a held high-volume node, taken on a close through its delta line,
and the mirror. Each case is a scene built to fire it and one change that makes it refuse."""

from __future__ import annotations

from typing import Any

from app.analysis import hidden
from app.market.delta import Candle
from app.strategies.base import Context
from app.strategies.hvn_reclaim import HvnReclaim

T = 1_800_000_000
STEP = 300
MID = 107.0  # the mirror's axis: price p becomes 2 * MID - p
NODE = [(102.0, 30.0, ""), (103.0, 90.0, ""), (104.0, 100.0, "hvn"), (105.0, 80.0, ""), (106.0, 20.0, "")]  # 103-105 is the node: 102.5 to 105.5


def scene(side: int = 1, held: bool = True, drop: bool = True, delta: float = -1.0, through: float = 105.4) -> tuple[dict[str, Any], list[dict[str, Any]], list[Candle]]:
    """Price at 110, then four bars at the node with `delta` on each, then a bar closing at `through`.
    side -1 mirrors it all: a rally into the node, buyers lifting, a close under the line."""
    flip = lambda p: p if side > 0 else 2 * MID - p  # noqa: E731
    pre = [(110.0 if drop else 104.0, 111.0, 109.0, 110.0 if drop else 104.0)] * 20
    run = [(106.0, 106.5, 103.2, 104.4), (104.4, 105.0, 103.0 if held else 100.0, 104.0),
           (104.0, 105.2, 103.4, 104.8), (104.8, 105.0, 103.6, 104.6)]
    last = (104.6, 105.6, 104.5, through)
    bars = [*pre, *run, last]
    candles = [Candle(T + i * STEP, flip(o), max(flip(h), flip(lo)), min(flip(h), flip(lo)), flip(c), 10.0) for i, (o, h, lo, c) in enumerate(bars)]
    levels = [[103.0, 2.0, 7.0], [104.0, 3.0, 13.0], [105.0, 2.0, 42.0]]  # the red delta is heaviest at 105
    tape = []
    for i, (o, h, lo, c) in enumerate(bars[20:], start=20):
        rows = levels if i < 24 else [[105.0, 30.0, 5.0]]
        tape.append({"time": T + i * STEP, "open": flip(o), "high": max(flip(h), flip(lo)), "low": min(flip(h), flip(lo)), "close": flip(c),
                     "delta": (delta if i < 24 else 25.0) * (1 if side > 0 else -1) * 10,
                     "levels": [[flip(p), b if side > 0 else s, s if side > 0 else b] for p, b, s in rows]})
    nodes = [{"price": flip(p), "volume": v, "kind": k} for p, v, k in NODE]
    profile = {"session": {"nodes": sorted(nodes, key=lambda n: n["price"])}}
    return profile, tape, candles


def decide(profile: dict[str, Any], tape: list[dict[str, Any]], candles: list[Candle]) -> Any:
    flow = {"ready": True, "footprint": tape}
    return HvnReclaim().decide(Context("BTCUSD", "BTC", "5m", candles, structure={"profile": profile}, flow=flow, cost_pct=0.02))


def test_the_node_is_the_hvn_widened_over_the_neighbours_that_traded_most_of_its_peak() -> None:
    profile, *_ = scene()
    assert hidden.zones(profile) == [(102.5, 105.5)]  # 102 traded 30% of the peak and 106 20%: outside


def test_a_close_through_the_heavy_red_delta_of_a_held_node_buys_it_with_the_stop_under_the_selling() -> None:
    profile, tape, candles = scene()
    [setup] = hidden.read(profile, tape)
    assert setup["side"] == "buy" and setup["state"] == "triggered" and setup["line"] == 105.0 and setup["extreme"] == 103.0
    d = decide(profile, tape, candles)
    assert d.side == "buy" and d.entry == 105.4 and d.stop < 103.0 and d.target == 111.0  # the high before the drop
    assert "sellers hit" in d.reason


def test_the_mirror_sells_a_rally_into_a_node_where_buyers_were_trapped() -> None:
    profile, tape, candles = scene(side=-1)
    [setup] = hidden.read(profile, tape)
    assert setup["side"] == "sell" and setup["state"] == "triggered"
    d = decide(profile, tape, candles)
    assert d.side == "sell" and d.stop > 111.0 and d.target == 2 * MID - 111.0 and "buyers lifted" in d.reason


def test_a_bar_still_under_the_line_is_armed_and_waits() -> None:
    profile, tape, candles = scene(through=104.9)
    [setup] = hidden.read(profile, tape)
    assert setup["state"] == "armed"
    d = decide(profile, tape, candles)
    assert d.side is None and d.reason.startswith("waiting") and "above 105.00" in d.reason


def test_it_refuses_a_node_that_was_pushed_through_or_never_met_heavy_selling() -> None:
    profile, tape, candles = scene(held=False)  # a wick to 100, well past 102.5
    assert hidden.read(profile, tape) == []
    profile, tape, candles = scene(delta=+1.0)  # the tape at the node was green: nobody was selling into it
    assert hidden.read(profile, tape) == []
    assert decide(profile, tape, candles).side is None


def test_it_refuses_a_close_through_the_line_that_is_a_bar_old_and_a_node_price_never_dropped_into() -> None:
    profile, tape, candles = scene()
    late = [*tape[:-1], dict(tape[-2] | {"time": tape[-2]["time"], "close": 105.3}), tape[-1]]  # the bar before already closed above 105
    assert hidden.read(profile, late[1:]) == []
    profile, tape, candles = scene(drop=False)  # it was at the node already: no drop to buy
    assert decide(profile, tape, candles).side is None


def test_it_waits_when_the_tape_is_not_on_the_bar_that_closed() -> None:
    profile, tape, candles = scene()
    assert "tape" in decide(profile, tape[:-1], candles).reason
