# Adding a strategy

A strategy is **one file** in `backend/app/strategies/`. The registry finds it by looking, the
settings store its switches, the Strategies page draws its form from its `Params`. Nothing else is
edited. Deleting the file removes the strategy; the trades it made stay in the history under its name.

## A position on the perpetual

Start from `backend/app/strategies/_template.py`:

```bash
cp backend/app/strategies/_template.py backend/app/strategies/donchian_4h.py
```

Then, in the new file:

1. Rename the class and set `name` (stable forever: trades and settings are keyed by it), `label`,
   `summary`, `stop_rule`, `target_rule`, `interval` (`5m` `15m` `1h` `4h` `1d`) and `lookback`.
2. Put every number you may want to tune in its `Params` model, with a default, bounds and a
   `description`. Behaviour must be identical at the defaults to what you tested.
3. Write `decide(ctx)`: closed bars in, a `Decision` out. Pure: no clock, network, database or
   orders. Return `none("why")` when it does nothing. When it trades, the stop is where the idea is
   wrong and the target a price beyond the entry.
4. A strategy sees the closed bars of its own `interval` and nothing else, so everything it reads
   is in the stored history and it can be backtested.
5. A strategy held for days sets `trails = False`: the guard's trailing stop (from +1R: half the best gain kept, and 1R behind)
   gave back most of a 4h trend's edge in backtests. Its stop then stays where `decide()` set it.

## An option structure

Subclass `OptionStrategy` (`app/strategies/base.py`). See `iron_condor.py` for the shape:

- `view`, `premium` (`credit`/`debit`) and `risk` (`defined`/`undefined`) describe it. A `bullish` or
  `bearish` view shares one slot per way across BTC and ETH with every other one-way option structure.
  A one-way score adds `regime.chasing` (and a debit `regime.directionless`): no bet after its move has run, or without one.
  `required_checks` names which assessment checks bind (default: a seller's four).
- `Params` extends `OptionParams` (expiry window, minimum POP, credit/width), plus its own
  strike numbers. `_options.py` has the common ones.
- `pick(quotes, spot)` returns `(quote, side)` pairs from one expiry's chain, using the pickers in
  `app/options/strategies.py` (`otm_by_delta`, `atm`, `wing`).
- `search = ("short_delta", SHORT_DELTAS)` (see `_options.py`) lets the auto-trader build it on every expiry in its
  window and at each of those values, and offer the one with the most expected per unit risked per day (`autotrader.best_plan`).
- `score(regime)` returns 0–100 and the reason for every point, from the helpers in
  `app/options/regime.py`. A strategy needs `MIN_SCORE` (60) before it is built.
- Override `expiry(ctx)` or `build(ctx, expiry)` only if it does not trade a strike rule on the
  nearest expiry in its window (see `expiry_hero.py`).
- A structure whose legs expire on different days (see `yt_btc_multi_expiry.py`) builds its own `Plan`.
  `Plan.expiry` is the earliest leg's; the plan can also carry `exit_at` (the guard closes it at the
  market from then), `take_profit_pct` (0: none), `stop_loss_pct` and `max_qty` (a cap on whole sets).
  Its `required_checks` must leave out what is priced at one expiry (POP, edge) and set
  `edge_gated = False`, or the auto-trader's `MIN_EDGE` refuses it. Keep its loss bounded: `risk` binds.
- `Plan.stop_loss_usd` is a hard loss limit in money per set; `once_per_expiry = True` stops a second entry on an
  expiry the strategy has already traded (kept in the database); `exit_at` equal to the expiry holds it to settlement.
- A strategy that changes an open structure sets `adjusts = True` and implements `adjust(ctx, st, legs)`, which
  returns an `Adjustment` (legs to close, then legs to open) or None. The guard asks it on every check; the engine
  does the two steps in order (`TradingService.adjust`). Read the state from `legs`, never from memory, so a half-done
  adjustment is finished after a restart and a finished one is not repeated (see `yt_btc_monthly_put_ratio.py`).

Pricing, the checks, sizing, execution and exits are shared: a strategy file never touches them.

## Prove it before it trades

```bash
cd backend
../.venv/bin/pytest tests/test_directional.py   # add a test: one context that fires it, one that refuses
../.venv/bin/python -m app.backtest.perp donchian_4h --underlying BTC          # stored bars, live exits
../.venv/bin/python -m app.backtest.perp donchian_4h --params '{"reward_r": 2}' # another setting
make check
```

The backtester runs the same `decide()` the engine trades, enters on the next bar's open, applies
the live trailing stop, stop slippage, fees and funding, and reports walk-forward folds and a Monte
Carlo of the drawdown. If most folds lose, delete the file.

## Switching it on

A new strategy starts **off and on paper**. On the Strategies page: switch it on, pick its symbols,
adjust its settings. Its record builds up in R. Sizing follows the record (`trading/edge.py`):

- under 30 automatic trades it gets the configured risk;
- proven losing over 30 or more trades (its whole 95% range below zero), it gets nothing;
- proven winning, up to twice the risk;
- on Delta real money, nothing until paper has proven it.

"Trade on Delta too" is a separate switch per strategy, behind the account-wide
"automatic entries on Delta" switch.

## Removing one

Delete the file. Its stored settings are dropped on the next start. Close its open positions first;
otherwise the guard still manages them, named by their legs.
