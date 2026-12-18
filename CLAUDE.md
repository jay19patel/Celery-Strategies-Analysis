# Engineering Guide

## System Purpose

TradeBuddy trades Delta Exchange India (BTC, ETH, XAUT): defined-risk option structures (iron
condor, iron butterfly, credit spreads, the expiry hero) and positions on the perpetuals,
automatically from strategy rules and manually from the dashboard, on two independent brokers: the
built-in paper broker and Delta. **Every strategy is one file in `backend/app/strategies/`.**

Two independent apps:

- `backend/` — FastAPI + the engine (market feed, trading, guard, auto-trader, notifications),
  SQLite through SQLModel, timed jobs on APScheduler inside the engine. Port 8000.
- `frontend/` — Next.js 16 (App Router, TypeScript), Tailwind v4, shadcn/ui, SWR, recharts,
  lightweight-charts. Port 3000; it proxies `/api` to the backend (`next.config.ts`), and the live
  WebSocket connects to the backend's `/ws` directly.

**Paper is active and auto-trading by default. Delta is opt-in, on demo by default, and its
auto-trading is off at every engine start; a strategy reaches Delta only with its own `live` switch, paper only with its `paper` switch.**
Runtime settings (31) live in SQLite and are edited on the Settings page; each strategy's
own numbers are its `Params`, edited on the Strategies page. `.env` holds only process bootstrap. No Celery, Redis or Postgres: one process, one writer (`docs/review/04_target_architecture.md`).

## Architecture

```
Delta WS (tickers) ────────────────────┐
Delta REST (chain every 30s, bars 5m) ─┴─► MarketFeed ─► Desk (chain, regime, plan, assess)
                                                           │
   strategies/*.py (auto-discovered by registry.py)        │
     ├─ perp:    StrategyRunner (20s, closed bars) ────────┤
     └─ options: AutoTrader (15 min, per strategy expiry) ─┤
   Trade page ─► routes/trading, /trading/perp ───────────┴─► TradingService.gate (+ risk.py) / open / close ─► Broker (paper | delta)
   Guard (5s: TP/SL/trail/expiry, 30s: daily loss + drawdown stop) ─► TradingService.close / settle_expired
   Reconciler (5 min) ─► Delta positions vs the desk; a mismatch blocks Delta entries
   EventHub ─► event log (SQLite), /ws dashboards, Notifier (Telegram, email)
```

- `app/engine.py` — wires every component once and owns the schedule. It is the only writer of
  trading state, settings and toggles, in one process, enforced by a file lock beside the database
  (a second engine refuses to start). At start it recovers structures a crash left `opening`/`closing`.
- `app/core/` — `db.py` (SQLite, WAL, incremental auto-vacuum; `maintain` hourly), `models.py` (every table),
  `logstore.py` (every WARNING/ERROR as one counted event-log row per message per 10 minutes), `events.py` (`EventHub`: each
  subscriber has its own queue, so a slow notifier never delays anything), `scheduler.py`
  (APScheduler wrapper that records every run for the System page), `security.py` (PIN, sessions).
- `app/settings.py` — every runtime setting as one Pydantic model: ranges, choices and the
  fail-closed rules live here. `strategies` holds each strategy's `StrategyConfig` (enabled, live,
  underlyings, params that differ from its defaults); `from_stored` migrates older settings.
- `app/market/delta.py` — the only code that talks to Delta REST. `feed.py` — the only code that
  talks to the Delta WebSocket, plus the REST refresh that keeps the book complete and working when
  the socket is refused; it cleans every bar (`clean_candles`: a bad print is dropped or its wick
  trimmed). `options.py` — quotes and chain arithmetic (ATM IV, skew, put/call, max pain, walls,
  implied move). `resample.py` — higher timeframes folded from one stored base, on the clock.
- `app/options/` — pure, no clock beyond what is passed, no network:
  `pricing.py` (payoff, exact max profit/loss and breakevens from the strike knots, POP and expected
  value under a driftless lognormal), `strategies.py` (the `Plan`, the strike pickers, a hand-built
  structure; priced at bid for sales and ask for purchases), `regime.py` (volatility premium and
  direction, and the score helpers strategies compose), `assess.py` (a plan priced and checked:
  liquidity, credit/width, POP, **edge at realised vol** — missing realised vol fails it), `gex.py` (gamma exposure, read by the regime).
- `app/strategies/` — **one file per strategy**. `base.py` defines `Strategy` (perpetual: pure
  `decide()` on closed bars) and `OptionStrategy` (`expiry()`, `score()`, `pick()`/`build()`), each
  with a Pydantic `Params`. `registry.py` imports every module not starting with `_` and registers
  each concrete subclass by `name`. `_options.py` holds shared helpers; `_template.py`
  is the copy-me file.
- `app/trading/service.py` — the only code that opens and closes structures. Bought legs fill first
  on entry and sold legs are bought back first on exit, so a short is never naked mid-way; a failed
  leg unwinds what filled. `desk.py` — the read side shared by the Trade page and the auto-trader.
  `guard.py` — exits, the daily loss limit and the drawdown stop. `autotrader.py` — the option
  strategies' decision cycle. `runner.py` — the perpetual strategies. `risk.py` — the trading day,
  halts, the kill switch, reconciliation blocks and the portfolio rules. `reconcile.py` — Delta's
  positions against the desk. `edge.py` — each strategy's measured edge in R and the size it earns.
  `track.py` — a trade's track: 5-minute candles of the price it was held through and the P&L it
  showed (the guard's own readings, opening and closing fills included), how high and low that went
  and when; shown in the position's detail.
- `app/discovery/` — offline, read-only: `regime.py` (daily regimes, point in time), `search.py` (a space's few candidates, the in-sample/held-out split with an embargo), `gate.py` (the anti-overfitting checks), `supervisor.py` (CANDIDATE → VALIDATED → PAPER_LIVE → LIVE_SMALL → LIVE_SCALED → DEPRECATED, pauses, daily and open-position breakers), `config.py` (every bound and threshold), `run.py`. It holds no broker and writes no setting: a pass is a report, and `live` stays a person's switch.
- `app/brokers/` — a broker executes one leg (IOC limit) and reports its account; structures are the
  trading service's, recorded the same way for both brokers.
- `app/notify/` — Telegram and email, fed by events; the daily report.

## Invariants

Enforced by tests (`backend/tests`). Breaking one should fail the build.

1. **Fail closed.** Delta is inactive and on demo by default. Real money needs
   `LIVE_CONFIRM_PHRASE`. Delta auto-trading is off at every start and after any change to the Delta
   account or keys.
2. **One structure per broker × request.** The structure id is derived from the broker and the
   request id (a dashboard ticket, or `auto-<decision id>`); a retry opens nothing twice. Each leg
   order's `client_order_id` derives from the structure.
3. **Timeout is not rejection.** A `BrokerTimeout` is looked up by `client_order_id`, never resent.
   Unresolved, the structure is `error` and that broker opens nothing new until it is closed.
4. **Never naked mid-way.** Entry fills bought legs first; exit buys back sold legs first, and a
   short that cannot be bought back stops the sale of its protection. A failed entry unwinds.
5. **Brokers are independent.** Every gate is per broker; one halting never touches another.
6. **The broker decides.** Before an entry the account is read; if that fails, no trade.
7. **Exits read what closing would book** — bids for longs, asks for shorts, every fee
   (`TradingService.valuation`). Without a fresh quote on every leg, the guard decides nothing but
   the expiry rules. A stop holds `STOP_CONFIRM_CHECKS` (3) checks in a row unless the spot is past a
   breakeven. A defined-risk credit (spread, condor, butterfly) is held to settlement —
   no stop, take profit or time exit: its worst case is its wings and it was sized on that. A strategy
   may give its structure its own exit time (`Plan.exit_at`, kept as `Structure.exit_at`): the guard
   closes it at the market then, and a leg of a later expiry is never settled at intrinsic. A strategy that
   `adjusts` is asked by the guard to roll a leg of its open structure (`TradingService.adjust`: the buy-back first, then
   the new sale; a failure leaves less risk than before, and the strategy finishes it from the legs). On Delta a
   perpetual's stop is also left with the exchange at entry; if it cannot be placed the position is closed.
8. **Absence over staleness.** A perpetual price older than 30s or an option quote older than 120s
   is no price; nor is a pulled book — an option side further from its mark than 60% of it and 0.05%
   of spot (`options.fair_side`), a perpetual side 2% from its mark. A strategy stopped out on an
   underlying is not re-entered there the same trading day, options and perpetuals alike.
9. **Secrets stay in the process.** No endpoint returns a key, secret or token; `Settings.public()`
   masks them; `SettingsChanged` carries field names only.
10. **Private by default.** Every `/api` route and `/ws` needs the PIN session unless listed in
    `PUBLIC_PATHS`; `/ws` is checked before `accept()`, on the session cookie or a one-time,
    60-second ticket from `/api/auth/ws` (a dashboard on another host sends no cookie to it).
11. **Every attempt is written down.** Each option cycle that reaches a broker is a
    `Decision` row with what it saw, every strategy it considered and why each was dropped,
    and what each broker did. A skip before any broker is not stored.
12. **Bounded, for years of uptime.** Ticks are never stored. Bars (15m a year, 1m 30 days) and
    option-chain snapshots (`data/chains/`, 90 days) are kept for backtests; a trade's track (`TradeCandle`)
    is kept with the trade; events 30 days,
    warnings and errors 90, decisions and signals 90. No in-memory cache
    is keyed by something that grows forever (an option listing, a client address); the Delta product
    cache is bounded. A skip is shown live and never stored. Market history is stored only from the
    live exchange: testnet prints never enter it.
13. **No unbounded loss on real money.** A structure without a bounded max loss is refused on Delta
    live; elsewhere it is sized on a move of three expected moves, not on its stop.
14. **Size follows a measured edge.** Every fee is charged with India's 18% GST. Automatic entries
    risk `risk_per_trade_pct` times `TradingService.risk_scale`, read on the strategy's current
    `version` only, from its closed automatic trades on every broker (`TradingService.record`: paper
    trades count, so paper is where an edge is shown): a strategy proven losing over
    30+ trades (its whole 95% range in R below zero),
    or still losing on average after 50, gets nothing; one proven winning — with at least 5 losses
    in its record — a quarter Kelly on the low end of the range (1-2x); and on Delta live anything
    not yet proven on paper gets nothing.
    With `margin_per_trade_pct` a perpetual is sized on the capital it takes (that share of equity as margin),
    a stop costing at most 2% of equity; options keep the risk sizing.
    The underlying's 30-day realised volatility in the top 20% of its year halves the risk.
    Losing days back to back cool it off (`edge.streak_scale`): the session after a red day trades half
    the risk, after two a quarter, after three none; a red day lost at least one trade's risk (a
    smaller loss is a flat day), and a day with no closed trade ends the count.
    A drawdown of 10% from the broker's equity peak halves the risk, 20% quarters it, and
    `max_drawdown_pct` (25%) stops every entry and closes every position until resumed by hand.
15. **Bars are fitted to the mark.** A stored traded bar never leaves its mark-price bar's range by
    more than `MARK_BAND`: Delta prints junk on the ETH perpetual and revises it out later.
16. **One engine, recovered.** A second engine on the same database refuses to start. A structure a
    crash left `opening` or `closing` goes to `error` at start, its recorded fills on its legs and its
    unanswered orders marked unknown, so the guard looks them up and gets it flat.
17. **Stop all stops.** The kill switch (`risk.kill_state`, in the database) refuses every entry on
    every broker, manual included, until resumed; then every position is closed.
18. **The portfolio caps automatic risk.** Per broker, automatic entries hold one position per
    underlying across every family on Delta (the exchange nets a symbol into one position) and one
    per strategy and underlying on paper, which measures every strategy, and on BTC and ETH together one
    option structure betting each way (its strategy's `view`, `AutoTrader._room`); on both, their worst cases
    stay within `MAX_HEAT_PCT` (4%) of equity, and those pointing the same way across underlyings
    within `MAX_SAME_WAY_PCT` (3%): BTC and ETH are one bet. Paper perpetuals pay funding at each 8h
    settlement, as on the exchange.
19. **The desk matches the exchange.** Delta positions are reconciled with open structures at start
    and every 5 minutes; a mismatch blocks Delta entries until they agree. It never trades to fix one.

## Extension Points

### Strategy

One file in `backend/app/strategies/` — nothing else. Follow `docs/ADDING_A_STRATEGY.md` (or the
`add-strategy` project skill): copy `_template.py`, put its numbers in `Params`, test that it fires
and refuses, backtest it, `make check`. It starts on, on paper (set `default_on = False` to hold it back). Delete the file to remove it.

### Broker

Implement `Broker` (`brokers/base.py`): `account`, `leverage`, `execute` (IOC at the limit or refuse,
idempotent on `client_order_id`, `BrokerTimeout` when unsure), `lookup`, `settle`, and `protect`/`unprotect`
(a reduce-only stop held by the exchange; return "" when the broker holds none). Register it in
`Engine.brokers`, add it to `BROKERS` and a `<name>_active` / `auto_<name>` setting.

### Setting

Only if the owner can make the decision well and no strategy owns it (then it is that strategy's
`Params`). A field on `Settings` with its range; it appears in `/api/settings` with its limits. Add
the input on the Settings page (`frontend/src/components/settings/sections.tsx`), under `Advanced`
unless most owners need it. If it changes where orders go, add it to `DELTA_ROUTING_FIELDS`.

### Page

A folder under `frontend/src/app/(dashboard)/`, an entry in `components/layout/nav.ts`, reads via
`useApi()` (SWR), writes via `api()`. Live refresh: map the event type to the cache prefixes it
invalidates in `lib/live.tsx`.

## Commands

```bash
make dev                   # backend :8000 + dashboard :3000, hot reload (dev-backend / dev-frontend alone)
make demo                  # two sample trades with tracks on Performance (demo-clear removes them)
make docker                # backend only, in Docker (docker-compose.yml); data in the tradebuddy-data volume
make install               # .venv with the backend, npm install for the dashboard
make check                 # ruff, eslint, tsc, pytest
cd backend && ../.venv/bin/python -m app.backtest.perp trend_4h_short --underlying BTC   # perp backtest on stored bars (live exits)
cd backend && ../.venv/bin/python -m app.backtest.perp breakout_4h_long --grid '{"channel": [40, 55, 70]}' --trials 25   # robustness + deflated Sharpe
cd backend && ../.venv/bin/python -m app.backtest.options --underlying BTC
cd backend && ../.venv/bin/python -m app.discovery.run --data-dir "<dir of BTCUSDT_4h_*.csv>"   # search, gate and stage the perp strategies; writes data/discovery/latest.json   # option strategies replayed on data/chains
cd backend && ../.venv/bin/python -m app.review --days 7   # closed trades by strategy and exit, option cycles by what stopped them (docs/review/07_performance_plan.md)
```

Tests run the engine's parts over a real captured option chain (`tests/fixtures/btc_chain.json`)
with a stub REST client: no network, no running server.

## Change Rules

- Keep live trading fail-closed.
- Parameterised SQL only.
- Never return a credential from an endpoint.
- Add a dependency only with a runtime owner.
- Every behaviour change ships with a test. Say so when behaviour changes.

## Working Rules

These bias toward caution over speed. For a trivial task, use judgement.

### Think before coding

Don't assume, don't hide confusion, surface tradeoffs.

- State assumptions explicitly; if uncertain, ask.
- If a request has more than one reading, present them — don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop, name what is confusing, and ask.

### Simplicity first

The minimum code that solves the problem, nothing speculative.

- No features beyond what was asked.
- No abstraction for single-use code.
- No flexibility or configurability nobody requested.
- No error handling for impossible cases.
- If it is 200 lines and could be 50, rewrite it.

The test: would a senior engineer call this overcomplicated? If yes, simplify.

### Surgical changes

Touch only what you must; clean up only your own mess.

- Don't "improve" adjacent code, comments or formatting.
- Don't refactor what isn't broken.
- Match the surrounding style, even where you would do it differently.
- Unrelated dead code gets mentioned, not deleted.
- Remove the imports, variables and functions YOUR change orphaned — and only those.

The test: every changed line traces directly to the request.

### Goal-driven execution

Define success, then loop until it is verified.

- "Add validation" → write tests for invalid input, then make them pass.
- "Fix the bug" → write a test that reproduces it, then make it pass.
- "Refactor X" → tests pass before and after.

For multi-step work, state the plan as steps with their checks:

```
1. [step] → verify: [check]
2. [step] → verify: [check]
```

Strong criteria let the work run independently; "make it work" needs constant
clarification. These rules are working if diffs carry fewer unnecessary changes,
fewer rewrites follow from overcomplication, and the clarifying question comes
before the implementation rather than after the mistake.
