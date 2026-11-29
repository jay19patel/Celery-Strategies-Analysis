"""The hidden buyer under red delta (and its mirror, the hidden seller under green delta).

Price falls into a high-volume node, where a lot already traded. Inside it the tape is red: sellers
hit market orders on several bars. Yet price will not go below the node — someone is bidding with
limit orders and taking all of it. The sellers are trapped. The trade is not taken on the absorption
itself but on its proof, a close above the highest price at which the red delta was heavy:

    node       a volume-profile HVN of today or yesterday, widened over the neighbours that traded at
               least `ZONE_FRAC` of its peak (`zones`)
    held       the bars at the node, in a run up to the bar before the last, leaned the aggressive
               way on at least `MIN_HEAVY` of them, none closed through the node's far edge, and none
               went more than `WICK` bar ranges past it
    line       the highest price in the node whose delta was red and at least the node's average size
    armed      the last bar is still waiting under the line
    triggered  the last bar closed through it, the one before did not

Pure: the profile and the footprint in, setups out, so a strategy and the dashboard read the same
thing. Each carries its zone, line, the extreme of the push (where the stop goes) and a sentence.
"""

from __future__ import annotations

import statistics
from typing import Any

ZONE_FRAC = 0.6  # a node joins the zone while its volume is at least this share of the peak's
MIN_HEAVY = 2  # bars at the node that leaned the aggressive way before it counts as absorbed
WICK = 0.5  # how far past the node's edge a wick may go, in average bar ranges, and the node still hold


def zones(profile: dict[str, Any] | None) -> list[tuple[float, float]]:
    """The high-volume nodes of today's and yesterday's profile as (low, high) price bands."""
    out: set[tuple[float, float]] = set()
    for scope in ("session", "previous"):
        nodes = ((profile or {}).get(scope) or {}).get("nodes") or []
        if len(nodes) < 2:
            continue
        half = (nodes[1]["price"] - nodes[0]["price"]) / 2
        for i, n in enumerate(nodes):
            if n.get("kind") != "hvn":
                continue
            floor = ZONE_FRAC * n["volume"]
            lo = hi = i
            while lo > 0 and nodes[lo - 1]["volume"] >= floor:
                lo -= 1
            while hi < len(nodes) - 1 and nodes[hi + 1]["volume"] >= floor:
                hi += 1
            out.add((nodes[lo]["price"] - half, nodes[hi]["price"] + half))
    return sorted(out)


def read(profile: dict[str, Any] | None, footprint: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every armed or just-triggered setup. `footprint` is the closed bars, oldest first (`flow.read`)."""
    if len(footprint) < MIN_HEAVY + 2:
        return []
    buffer = WICK * statistics.fmean(b["high"] - b["low"] for b in footprint)
    *prior, last = footprint
    out = []
    for lo, hi in zones(profile):
        for side in (1, -1):
            found = _setup(side, lo, hi, prior, last, buffer)
            if found:
                out.append(found)
    return out


def _setup(side: int, lo: float, hi: float, prior: list[dict[str, Any]], last: dict[str, Any], buffer: float) -> dict[str, Any] | None:
    """side +1: sellers hit the node from above and price held (a hidden buyer); -1: the mirror."""
    far = (lambda b: b["low"]) if side > 0 else (lambda b: b["high"])  # how deep a bar went into the node
    edge = lo if side > 0 else hi  # the node's far edge: where it would break
    run: list[dict[str, Any]] = []
    for b in reversed(prior):  # the bars that have been at the node, up to the one before the last
        if not (b["low"] <= hi if side > 0 else b["high"] >= lo):
            break
        run.append(b)
    run.reverse()
    heavy = [b for b in run if side * b["delta"] < 0]
    if len(heavy) < MIN_HEAVY:
        return None
    extreme = (min if side > 0 else max)(far(b) for b in run)
    if side * (extreme - edge) < -buffer or any(side * (b["close"] - edge) < 0 for b in run):
        return None  # it went through the node: nothing held
    delta: dict[float, float] = {}
    for b in run:
        for price, bought, sold in b["levels"]:
            if lo <= price <= hi:
                delta[price] = delta.get(price, 0.0) + bought - sold
    if not delta:
        return None
    mean = statistics.fmean(abs(d) for d in delta.values())
    trapped = [p for p, d in delta.items() if side * d < 0 and abs(d) >= mean]
    if not trapped:
        return None
    line = max(trapped) if side > 0 else min(trapped)
    if side * (last["close"] - line) > 0:
        if side * (prior[-1]["close"] - line) > 0:
            return None  # it closed through the line a bar ago: late
        state = "triggered"
    elif side * (last["close"] - edge) < 0 or side * (far(last) - edge) < -buffer:
        return None  # the last bar broke the node
    else:
        state = "armed"
    who, took, ends = ("sellers hit", "red", "tops out") if side > 0 else ("buyers lifted", "green", "bottoms out")
    return {
        "side": "buy" if side > 0 else "sell", "zone": [lo, hi], "line": line, "extreme": extreme,
        "heavy": len(heavy), "bars": len(run), "first": run[0]["time"], "state": state,
        "detail": (f"{who} market orders into the {lo:,.2f}-{hi:,.2f} volume node on {len(heavy)} of {len(run)} bars and price held "
                   f"{'above' if side > 0 else 'below'} {edge:,.2f}; the {took} delta {ends} at {line:,.2f}"),
    }
