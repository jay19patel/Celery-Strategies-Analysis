"""Positions on the perpetual: opened with their strategy's stop and target, closed by the guard at
those levels, sized so the stop costs the risk budget, and run by the strategy runner on closed bars."""

from __future__ import annotations

import time
from typing import Any

import pytest

import app.trading.runner as runner_mod
from app.analysis.service import MarketDesk
from app.errors import Refused
from app.settings import StrategyConfig
from app.strategies.base import Context, Decision, Strategy
from app.trading.guard import Guard
from app.trading.runner import StrategyRunner
from tests.conftest import lab_trades

PRICE = 80_000.0


@pytest.fixture
def perp(env: Any) -> Any:
    env.feed.set_perp(PRICE, bid=PRICE - 0.5, ask=PRICE + 0.5)
    return env


async def test_a_long_fills_at_the_ask_and_keeps_its_strategys_levels(perp: Any) -> None:
    start = await perp.paper.account()
    view = await perp.trading.open_directional("paper", "BTC", "buy", 10, 79_500, 81_000, "trend_4h_short", "auto", "req-perp-1", "why")
    assert view["status"] == "open" and view["instrument"] == "perp" and view["kind"] == "long"
    leg = view["legs"][0]
    assert leg["kind"] == "perp" and leg["entry_price"] == PRICE + 0.5
    units = 10 * 0.001
    assert view["max_loss"] == pytest.approx((PRICE + 0.5 - 79_500) * units + 2 * leg["entry_fee"])
    after = await perp.paper.account()
    # The notional is not spent: the wallet shows only the fee, equity only the fee and the spread.
    assert after.cash == pytest.approx(start.cash - leg["entry_fee"])
    assert after.margin_used == pytest.approx((PRICE + 0.5) * units / 10)


async def test_a_paper_perpetual_pays_funding_at_each_settlement_it_was_held_through(perp: Any) -> None:
    from app.brokers.paper import FUNDING_KEY, FUNDING_SECONDS
    from app.core.db import kv_set
    from app.market.feed import PerpQuote

    perp.feed.perps["BTCUSD"] = PerpQuote("BTCUSD", PRICE, PRICE, time.time(), {"bid": PRICE - 0.5, "ask": PRICE + 0.5, "funding_rate_pct": 0.01})
    long = await perp.trading.open_directional("paper", "BTC", "buy", 10, 79_500, 81_000, "trend_4h_short", "auto", "req-fund-l", "")
    opened = perp.trading.structure(long["id"])["opened_at"]
    last = opened // FUNDING_SECONDS * FUNDING_SECONDS  # the settlement before it opened: not its to pay
    kv_set(FUNDING_KEY, last)
    cash = (await perp.paper.account()).cash
    fee = perp.trading.structure(long["id"])["legs"][0]["entry_fee"]

    await perp.paper.charge_funding(now=last + 2 * FUNDING_SECONDS + 10)  # two settlements held through
    paid = 2 * 0.01 / 100 * PRICE * 10 * 0.001
    assert (await perp.paper.account()).cash == pytest.approx(cash - paid)
    assert perp.trading.structure(long["id"])["legs"][0]["entry_fee"] == pytest.approx(fee + paid)
    await perp.paper.charge_funding(now=last + 2 * FUNDING_SECONDS + 70)  # nothing new is due: nothing twice
    assert (await perp.paper.account()).cash == pytest.approx(cash - paid)

    closed = await perp.trading.close(long["id"])
    assert closed["fees"] == pytest.approx(fee + paid + closed["legs"][0]["exit_fee"])  # the P&L carries it


async def test_a_fill_worse_than_the_signal_is_recorded_as_slippage_in_r(perp: Any) -> None:
    # signal on a close of 79,900, filled at the ask 80,000.5: 100.5 worse on a 500.5 risk to the 79,500 stop
    view = await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-slip-1", "",
                                               signal_price=79_900.0)
    st = perp.trading.structure(view["id"])
    assert st["slippage_r"] == pytest.approx(-(PRICE + 0.5 - 79_900) / (PRICE + 0.5 - 79_500))
    assert perp.trading.slippage_record("trend_4h_short") == pytest.approx(st["slippage_r"], abs=1e-4)
    await perp.trading.close(view["id"])  # one position per symbol
    manual = await perp.trading.open_directional("paper", "BTC", "sell", 1, 80_500, 79_000, "manual", "manual", "req-slip-2", "")
    assert perp.trading.structure(manual["id"])["slippage_r"] is None  # a click has no decided price


async def test_the_guard_closes_at_the_stop_and_at_the_target(perp: Any) -> None:
    guard = Guard(perp.trading, perp.settings, perp.hub)
    stop = await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-perp-sl", "")
    perp.feed.set_perp(79_400, bid=79_399.5, ask=79_400.5)
    await guard.check_structures()
    closed = perp.trading.structure(stop["id"])
    assert closed["status"] == "closed" and closed["close_reason"].startswith("stop loss") and closed["pnl"] < 0

    perp.feed.set_perp(PRICE, bid=PRICE - 0.5, ask=PRICE + 0.5)
    short = await perp.trading.open_directional("paper", "BTC", "sell", 5, 80_500, 79_000, "flow_breakout", "auto", "req-perp-tp", "")
    perp.feed.set_perp(78_990, bid=78_989.5, ask=78_990.5)
    await guard.check_structures()
    won = perp.trading.structure(short["id"])
    assert won["status"] == "closed" and won["close_reason"].startswith("target") and won["pnl"] > 0


async def test_a_position_left_by_a_deleted_strategy_is_still_guarded(perp: Any) -> None:
    """26 Nov: exhaustion_fade was deleted with an ETH short still open on the server."""
    guard = Guard(perp.trading, perp.settings, perp.hub)
    view = await perp.trading.open_directional("paper", "BTC", "sell", 5, 80_500, 79_000, "trend_4h_short", "auto", "req-perp-gone", "")
    from app.core.db import session
    from app.core.models import Structure

    with session() as s:
        st = s.get(Structure, view["id"])
        assert st is not None
        st.strategy = "exhaustion_fade"
        s.add(st)
        s.commit()
    perp.feed.set_perp(80_600, bid=80_599.5, ask=80_600.5)
    await guard.check_structures()
    closed = perp.trading.structure(view["id"])
    assert closed["status"] == "closed" and closed["close_reason"].startswith("stop loss")


async def test_the_guard_closes_after_the_maximum_hold(perp: Any) -> None:
    from app.core.db import session
    from app.core.models import Structure

    view = await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-perp-hold", "")
    with session() as s:
        row = s.get(Structure, view["id"])
        row.expiry = time.time() - 1
        s.add(row)
        s.commit()
    await Guard(perp.trading, perp.settings, perp.hub).check_structures()
    assert perp.trading.structure(view["id"])["close_reason"].startswith("max hold")


async def test_levels_on_the_wrong_side_and_a_strategys_second_position_are_refused(perp: Any) -> None:
    with pytest.raises(Refused, match="stop below"):
        await perp.trading.open_directional("paper", "BTC", "buy", 5, 80_500, 81_000, "manual", "manual", "req-perp-bad", "")
    await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-perp-one", "")
    with pytest.raises(Refused, match="one per"):  # the same strategy on the same symbol, twice
        await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-perp-same", "")
    # on paper another strategy holds the symbol beside it; a hand-made position still meets any
    other = await perp.trading.open_directional("paper", "BTC", "sell", 5, 80_500, 79_000, "flow_breakout", "auto", "req-perp-two", "")
    assert other["status"] == "open"
    with pytest.raises(Refused, match="one per symbol"):
        await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "manual", "manual", "req-perp-hand", "")


async def test_an_options_structure_and_a_perp_position_do_not_block_each_other(perp: Any) -> None:
    perp.configure(max_spread_pct=100)
    await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-mix-1", "")
    condor = await perp.trading.open("paper", perp.desk.plan("BTC", "iron_condor"), 1, "manual", "req-mix-2")
    assert condor["status"] == "open"


def test_the_stop_sizes_the_position(perp: Any) -> None:
    size = perp.trading.perp_size
    narrow = size(1000, 1000, PRICE, PRICE - 200, 0.001, 0.0005, 10)
    wide = size(1000, 1000, PRICE, PRICE - 800, 0.001, 0.0005, 10)
    assert narrow > wide > 0  # a wider stop buys a smaller position, never a bigger loss
    loss_at_stop = wide * (800 * 0.001 + 2 * 0.0005 * PRICE * 0.001)
    assert loss_at_stop <= 1000 * perp.settings().risk_per_trade_pct / 100


# -- the runner --------------------------------------------------------------------------------------


class Always(Strategy):
    """Fires on every bar with fixed levels around the last close."""

    label = summary = stop_rule = target_rule = "test"
    interval = "5m"
    lookback = 10

    def __init__(self, name: str, reward: float) -> None:
        super().__init__()
        self.name, self.reward = name, reward  # type: ignore[misc]
        self.calls = 0

    def decide(self, ctx: Context) -> Decision:
        self.calls += 1
        price = PRICE
        return Decision("buy", f"{self.name} fired", entry=price, stop=price - 200, target=price + 200 * self.reward)


def use(monkeypatch: pytest.MonkeyPatch, perp: Any, *strategies: Strategy, symbols: list[str] | None = None) -> Any:
    """The runner given exactly these strategies, switched on: what the registry would hand it."""
    monkeypatch.setattr(runner_mod.registry, "enabled", lambda s, family: {st.name: st for st in strategies} if family == "perp" else {})
    # model_copy, not validation: the setting only admits the real strategies' names
    return perp.settings().model_copy(update={"strategies": {st.name: StrategyConfig(enabled=True, underlyings=symbols or []) for st in strategies}})


@pytest.fixture(autouse=True)
def no_day_bias(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake feed's "today" depends on the clock; the runner tests pin the bias to none."""
    from app.analysis.service import MarketDesk

    async def unready(self: Any, underlying: str) -> dict[str, Any]:
        return {"ready": False}

    monkeypatch.setattr(MarketDesk, "bias", unready)


async def test_a_signal_against_a_strong_day_bias_is_shown_and_not_taken(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.analysis.service import MarketDesk

    async def sold_hard(self: Any, underlying: str) -> dict[str, Any]:
        return {"ready": True, "label": "bearish", "score": -0.7}

    monkeypatch.setattr(MarketDesk, "bias", sold_hard)
    s = use(monkeypatch, perp, Always("long", 3.0))
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    assert await runner._symbol("BTC", s) == "BTCUSD: no signal"
    assert not perp.trading.structures("open") and runner.signals() == []
    assert "bearish (-0.70)" in runner.latest[("long", "BTCUSD")]["reason"]


async def test_the_runner_trades_every_signal_once_per_bar_each_strategy_on_its_own(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    slow, best = Always("slow", 1.5), Always("best", 3.0)
    s = use(monkeypatch, perp, slow, best)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    await runner._symbol("BTC", s)
    assert {h["strategy"] for h in perp.trading.structures("open")} == {"slow", "best"}  # one slot each, not one between them
    assert {r["strategy"]: r["action"] for r in runner.signals()} == {"best": "open", "slow": "open"}
    await runner._symbol("BTC", s)  # the same closed bar is never decided twice
    assert slow.calls == best.calls == 1


async def test_where_a_symbol_is_one_position_the_best_signal_gets_it(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Delta nets a symbol into one position: the strategies compete, and the gate names the loser's reason."""
    from app.trading import service as service_mod

    monkeypatch.setattr(service_mod, "per_strategy", lambda broker: False)
    slow, best = Always("slow", 1.5), Always("best", 3.0)
    s = use(monkeypatch, perp, slow, best)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    await runner._symbol("BTC", s)
    [held] = perp.trading.structures("open")
    assert held["strategy"] == "best"
    assert {r["strategy"]: r["action"] for r in runner.signals()} == {"best": "open"}  # the loser is not stored...
    assert "one per" in runner.latest[("slow", "BTCUSD")]["reason"]  # ...only shown live


async def test_a_measured_expectancy_beats_a_farther_target(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.trading import edge
    from app.trading import service as service_mod

    monkeypatch.setattr(service_mod, "per_strategy", lambda broker: False)  # one position per symbol: they compete
    records = {"slow": edge.measure([1.0, -0.5, 0.8, 0.6] * 10), "best": edge.measure([1.0] * 5)}  # proven vs unmeasured
    monkeypatch.setattr(perp.trading, "record", lambda name: records[name])
    slow, best = Always("slow", 1.5), Always("best", 3.0)
    s = use(monkeypatch, perp, slow, best)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    await runner._symbol("BTC", s)
    [held] = perp.trading.structures("open")
    assert held["strategy"] == "slow"


async def test_a_lab_only_strategy_trades_nowhere_and_leaves_the_slot_to_one_that_trades(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:

    lab_only, trades = Always("lab_only", 3.0), Always("trades", 1.5)
    s = use(monkeypatch, perp, lab_only, trades)
    s = s.model_copy(update={"strategies": s.strategies | {"lab_only": StrategyConfig(enabled=True, paper=False)}})
    assert s.strategy_brokers("lab_only") == [] and s.strategy_brokers("trades") == ["paper"]
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    await runner._symbol("BTC", s)
    [held] = perp.trading.structures("open")
    assert held["strategy"] == "trades"
    assert "lab only" in runner.latest[("lab_only", "BTCUSD")]["reason"]
    assert {t["strategy"] for t in lab_trades()} == {"lab_only", "trades"}  # both still measured


async def test_a_strategy_switched_off_for_a_symbol_is_not_evaluated_there(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    only_eth = Always("only_eth", 3.0)
    s = use(monkeypatch, perp, only_eth, symbols=["ETH"])
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    assert await runner._symbol("BTC", s) == "BTCUSD: no signal"
    assert only_eth.calls == 0 and not perp.trading.structures("open")


async def test_a_long_lookback_is_folded_from_the_15m_store_and_held_for_its_own_time(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The 1m base reaches back ~56 hours; a 4h strategy needs weeks. It gets 4h bars folded from the
    stored 15m series, and its position is held for the strategy's own time, not the setting's."""
    class Slow(Always):
        interval = "4h"
        lookback = 40  # the fake store's 800 15m bars hold 50 4h ones
        max_hold_hours = 240.0

        def decide(self, ctx: Context) -> Decision:
            self.seen = ctx.candles
            return super().decide(ctx)

    slow = Slow("slow", 3.0)
    s = use(monkeypatch, perp, slow)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    await runner._symbol("BTC", s)
    assert len(slow.seen) == 40 and all(c.time % 14_400 == 0 for c in slow.seen)
    held = perp.trading.structures("open")
    assert len(held) == 1
    assert held[0]["expiry"] - held[0]["opened_at"] == pytest.approx(240 * 3600, abs=5)


async def test_the_funding_rate_is_part_of_a_signals_cost(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    strategy = Always("costs", 3.0)
    s = use(monkeypatch, perp, strategy)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    calm = (await runner._context(strategy, "BTC", "BTCUSD", [{"time": 0, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}])).cost_pct
    perp.feed.perps["BTCUSD"].stats["funding_rate_pct"] = -0.05  # either sign: the side is not known yet
    paid = (await runner._context(strategy, "BTC", "BTCUSD", [{"time": 0, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}])).cost_pct
    assert paid == pytest.approx(calm + 3 * 0.05)  # a 24h hold meets three eight-hourly payments


# -- stops held by the exchange ----------------------------------------------------------------------


class Exchange:
    """Paper's fills, plus stops held the way an exchange holds them: placed, cancelled, or filled."""

    name = "delta"

    def __init__(self, paper: Any, refuse: bool = False) -> None:
        self.paper, self.refuse = paper, refuse
        self.stops: dict[str, dict[str, Any]] = {}  # client id -> the stop
        self.cancelled: list[str] = []
        self.sent: list[Any] = []

    def not_ready(self) -> str:
        return ""

    async def account(self) -> Any:
        return await self.paper.account()

    async def leverage(self, symbol: str) -> float:
        return 10.0

    async def execute(self, order: Any) -> Any:
        self.sent.append(order)
        return await self.paper.execute(order)

    async def lookup(self, cid: str) -> Any:
        stop = self.stops.get(cid)
        if stop is not None:
            return stop.get("fill")
        return await self.paper.lookup(cid)

    async def settle(self, order: Any, price: float) -> Any:
        return await self.paper.settle(order, price)

    async def protect(self, symbol: str, side: str, size: int, stop_price: float, cid: str) -> str:
        from app.errors import BrokerError

        if self.refuse:
            raise BrokerError("stop orders are not accepted")
        self.stops[cid] = {"symbol": symbol, "side": side, "size": size, "stop": stop_price, "id": f"ex-{len(self.stops)}"}
        return self.stops[cid]["id"]

    async def unprotect(self, symbol: str, order_id: str) -> None:
        self.cancelled.append(order_id)

    def trigger(self, price: float, fee: float = 0.1) -> None:
        from app.brokers.base import Fill

        for cid, stop in self.stops.items():
            stop["fill"] = Fill(cid, stop["size"], price, fee, "ex-fill")


@pytest.fixture
def exchange(perp: Any) -> Exchange:
    ex = Exchange(perp.paper)
    perp.brokers["delta"] = ex
    perp.configure(delta_active=True)
    return ex


async def test_an_entry_leaves_its_stop_with_the_exchange(perp: Any, exchange: Exchange) -> None:
    view = await perp.trading.open_directional("delta", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-ex-1", "")
    [stop] = exchange.stops.values()
    assert stop == {"symbol": "BTCUSD", "side": "sell", "size": 5, "stop": 79_500, "id": "ex-0"}
    assert perp.trading.structure(view["id"])["stop_order_id"] == "ex-0"


async def test_a_close_cancels_the_exchange_stop_first(perp: Any, exchange: Exchange) -> None:
    view = await perp.trading.open_directional("delta", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-ex-2", "")
    closed = await perp.trading.close(view["id"], "test")
    assert closed["status"] == "closed" and exchange.cancelled == ["ex-0"]
    assert closed["stop_order_id"] == ""


async def test_a_stop_the_exchange_filled_is_booked_not_sold_again(perp: Any, exchange: Exchange) -> None:
    guard = Guard(perp.trading, perp.settings, perp.hub)
    view = await perp.trading.open_directional("delta", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-ex-3", "")
    exchange.trigger(79_480.0)  # the process was away; the mark is back above the stop by now
    sent = len(exchange.sent)
    await guard.check_structures()
    closed = perp.trading.structure(view["id"])
    assert closed["status"] == "closed" and "exchange stop filled at 79,480.00" in closed["close_reason"]
    assert closed["legs"][0]["exit_price"] == 79_480.0
    assert len(exchange.sent) == sent and not exchange.cancelled  # nothing was sold twice


async def test_a_position_the_exchange_will_not_protect_is_closed(perp: Any) -> None:
    ex = Exchange(perp.paper, refuse=True)
    perp.brokers["delta"] = ex
    perp.configure(delta_active=True)
    view = await perp.trading.open_directional("delta", "BTC", "buy", 5, 79_500, 81_000, "trend_4h_short", "auto", "req-ex-4", "")
    assert view["status"] == "closed" and "exchange stop could not be placed" in view["close_reason"]


# -- the trailing stop ------------------------------------------------------------------------------


async def test_the_stop_trails_from_one_r_never_loosens_and_locks_the_gain_in(perp: Any) -> None:
    guard = Guard(perp.trading, perp.settings, perp.hub)
    view = await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 82_000, "flow_breakout", "auto", "req-trail-1", "")
    entry = view["legs"][0]["entry_price"]
    risk = entry - 79_500

    def stop() -> float:
        return perp.trading.structure(view["id"])["stop_price"]

    perp.feed.set_perp(entry + 0.8 * risk, bid=entry + 0.8 * risk - 0.5, ask=entry + 0.8 * risk + 0.5)
    await guard.check_structures()
    assert stop() == 79_500  # under 1R in profit: the strategy's stop stands
    perp.feed.set_perp(entry + 1.2 * risk, bid=entry + 1.2 * risk - 0.5, ask=entry + 1.2 * risk + 0.5)
    await guard.check_structures()
    assert stop() == max(entry + 1.2 * risk - risk, entry)  # at least break-even
    perp.feed.set_perp(entry + 2.5 * risk, bid=entry + 2.5 * risk - 0.5, ask=entry + 2.5 * risk + 0.5)
    await guard.check_structures()
    assert stop() == pytest.approx(entry + 1.5 * risk)  # 1R behind the best mark
    shown = perp.trading.structure(view["id"])
    assert shown["trail"]["active"] and shown["trail"]["moved_r"] == pytest.approx(2.5, abs=0.01)  # from -1R to +1.5R
    assert shown["stop_pct"] > 0 and shown["target_pct"] > 0  # the stop is now on the profit side
    perp.feed.set_perp(entry + 2.0 * risk, bid=entry + 2.0 * risk - 0.5, ask=entry + 2.0 * risk + 0.5)
    await guard.check_structures()
    assert stop() == pytest.approx(entry + 1.5 * risk)  # a pullback never loosens it
    back = entry + 1.4 * risk
    perp.feed.set_perp(back, bid=back - 0.5, ask=back + 0.5)
    await guard.check_structures()
    closed = perp.trading.structure(view["id"])
    assert closed["status"] == "closed" and closed["close_reason"].startswith("trailing stop") and closed["pnl"] > 0


async def test_the_trailed_break_even_covers_the_fees(perp: Any) -> None:
    """11 Nov: a long trailed to its entry closed at "break-even" and booked the fees as a loss."""
    guard = Guard(perp.trading, perp.settings, perp.hub)
    view = await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_900, 82_000, "flow_breakout", "auto", "req-trail-fee", "")
    entry = view["legs"][0]["entry_price"]
    risk = entry - 79_900
    even = entry * (1 + 2 * perp.trading.desk.cached_fee("BTCUSD").taker)
    assert entry + 0.05 * risk < even  # a stop at 1R behind a 1.05R peak would sit under the fees
    peak = entry + 1.05 * risk
    perp.feed.set_perp(peak, bid=peak - 0.5, ask=peak + 0.5)
    await guard.check_structures()
    assert perp.trading.structure(view["id"])["stop_price"] == pytest.approx(even)


async def test_a_strategy_that_holds_its_own_stop_is_never_trailed(perp: Any) -> None:
    guard = Guard(perp.trading, perp.settings, perp.hub)
    view = await perp.trading.open_directional("paper", "BTC", "buy", 5, 79_500, 90_000, "breakout_4h_long", "auto", "req-no-trail", "")
    peak = view["legs"][0]["entry_price"] + 3_000  # +6R
    perp.feed.set_perp(peak, bid=peak - 0.5, ask=peak + 0.5)
    await guard.check_structures()
    assert perp.trading.structure(view["id"])["stop_price"] == 79_500


async def test_a_trailed_exchange_stop_is_placed_before_the_old_one_is_cancelled(perp: Any, exchange: Exchange) -> None:
    view = await perp.trading.open_directional("delta", "BTC", "buy", 5, 79_500, 82_000, "flow_breakout", "auto", "req-trail-2", "")
    entry = view["legs"][0]["entry_price"]
    up = entry + 1.5 * (entry - 79_500)
    perp.feed.set_perp(up, bid=up - 0.5, ask=up + 0.5)
    exchange.refuse = True  # the new stop is refused: the old, wider one stays and nothing is cancelled
    await Guard(perp.trading, perp.settings, perp.hub).check_structures()
    held = perp.trading.structure(view["id"])
    assert held["stop_price"] == 79_500 and held["stop_order_id"] == "ex-0" and exchange.cancelled == []
    exchange.refuse = False
    await Guard(perp.trading, perp.settings, perp.hub).check_structures()
    moved = perp.trading.structure(view["id"])
    assert moved["stop_price"] > entry and moved["stop_order_id"] == "ex-1"
    assert list(exchange.stops) == [f"{view['id']}0k", f"{view['id']}1k"]  # placed under a new id...
    assert exchange.cancelled == ["ex-0"]  # ...and only then the old one went


async def test_a_stop_that_just_filled_is_not_moved(perp: Any, exchange: Exchange) -> None:
    view = await perp.trading.open_directional("delta", "BTC", "buy", 5, 79_500, 82_000, "flow_breakout", "auto", "req-trail-3", "")
    st, legs = perp.trading._load(view["id"])
    exchange.trigger(79_480.0)
    up = 81_500.0
    perp.feed.set_perp(up, bid=up - 0.5, ask=up + 0.5)
    await perp.trading.trail(st, legs)
    assert len(exchange.stops) == 1 and exchange.cancelled == []


def test_a_pulled_perpetual_book_is_no_price() -> None:
    """The ETH perpetual has traded at 0.05: a close priced off an emptied book would sell there."""
    from app.market.feed import parse_perp

    msg = {"symbol": "ETHUSD", "mark_price": "2240", "quotes": {"best_bid": "0.05", "best_ask": "2240.5"}}
    q = parse_perp(msg, time.time())
    assert q is not None and q.stats["bid"] is None and q.stats["ask"] == 2240.5


async def test_a_strategy_stopped_out_today_is_not_re_entered_on_that_symbol(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """4 Nov: the 9/15 cross on BTC was stopped at 21:40 and bought back fifteen minutes later."""
    s = use(monkeypatch, perp, Always("again", 3.0))
    first = await perp.trading.open_directional("paper", "BTC", "buy", 1, 79_500, 82_000, "again", "auto", "req-again-1", "")
    await perp.trading.close(first["id"], "stop loss: mark 79,500.00 reached the strategy's stop 79,500.00")
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    assert await runner._symbol("BTC", s) == "BTCUSD: no signal"
    assert not perp.trading.structures("open")
    assert "stopped out on BTCUSD earlier today" in runner.latest[("again", "BTCUSD")]["reason"]


async def test_the_lab_trades_every_signal_the_account_took_lost_the_slot_or_refused(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account takes one; the lab measures all of them, and says what the account did with each."""
    from app.trading import service as service_mod

    monkeypatch.setattr(service_mod, "per_strategy", lambda broker: False)  # one position per symbol: the other is refused

    slow, best = Always("slow", 1.5), Always("best", 3.0)
    s = use(monkeypatch, perp, slow, best)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)
    await runner._symbol("BTC", s)
    rows = {t["strategy"]: t for t in lab_trades()}
    assert set(rows) == {"slow", "best"} and all(t["status"] == "open" for t in rows.values())
    assert rows["best"]["taken"] and not rows["slow"]["taken"]
    assert "one per" in rows["slow"]["note"]


async def test_a_lab_that_fails_never_costs_the_account_its_entry(perp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lab writes to the database on every signal; if that breaks, the real trade still opens."""
    best = Always("best", 3.0)
    s = use(monkeypatch, perp, best)
    runner = StrategyRunner(perp.trading, MarketDesk(perp.feed, lambda: s, perp.hub), lambda: s, perp.hub)

    def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(runner.lab, "perp", broken)
    assert "opened" in await runner._symbol("BTC", s) and not lab_trades()


def test_a_margin_target_sizes_a_perpetual_on_the_capital_it_uses_and_a_wide_stop_still_shrinks_it() -> None:
    from types import SimpleNamespace

    from app.settings import Settings
    from app.trading.service import TradingService

    def size(stop: float, available: float = 1_000.0, **settings: Any) -> int:
        cfg = Settings(**({"risk_per_trade_pct": 0.5, "max_lots": 1_000} | settings))
        return TradingService.perp_size(SimpleNamespace(settings=lambda: cfg), 1_000.0, available, 100.0, stop, 1.0, 0.0, 10.0)

    assert size(99.0) == 5  # off: the loss at a 1% stop is 0.5% of 1,000
    assert size(99.0, margin_per_trade_pct=20) == 20  # on: 20 contracts of 100 at 10x is 200 of margin, 20% of equity
    assert size(95.0, margin_per_trade_pct=20) == 4  # a 5% stop may cost only 2% of equity: 20 / 5, a fifth of the margin target
    assert size(99.0, margin_per_trade_pct=20, max_lots=10) == 10  # the fat-finger cap still binds
    assert size(99.0, available=400.0, margin_per_trade_pct=20) == 10  # and a position never takes over a quarter of what is free
