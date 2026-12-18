# Performance review and plan — 2026-12-15

Why the paper account lost money on 12-14/15, why trailed trades did not end in profit, why almost no
option strategy opened, what was changed, and the routine that keeps it measured from here.

## Sources

| What | Where |
|---|---|
| 20 closed + 4 open trades, 5 option cycles, the event log | nj-studio database, 12-13 16:41 → 12-15 (after the clean) |
| Trail variants, 6 months | Binance BTC/ETH 5m and 15m bars, `app.backtest.perp.simulate`, Delta costs (0.13% round trip, 0.05% stop slippage) |
| Option scenarios | recorded chains `data/chains` (BTC 71, ETH 72, XAUT 49 cycles), replayed with the live desk code |
| Which realised volatility predicts the next day | stored 15m bars, one walk-forward sample a day: BTC 215, ETH 215, XAUT 60 |

## 1. Perpetuals: why they lose

On the server: **20 trades, −23.46, of which 10.56 is fees.**

| Strategy | Exit | Trades | P&L | Mean R | Best R on the way |
|---|---|---:|---:|---:|---:|
| ema_9_15 | stop | 5 | −17.79 | −1.02 | 0.22 |
| ema_9_15 | target | 2 | +5.32 | +1.25 | 1.25 |
| ema_9_15 | trailing stop | 8 | +0.06 | +0.04 | 0.85 |
| supertrend | stop | 2 | −15.43 | −0.99 | 0.42 |
| supertrend | trailing stop | 3 | +4.37 | +0.21 | 1.31 |

**Why a trailed trade was not a profit.** From +1R the stop moves to break-even and then follows 1R
behind. On a 5m signal candle a 1R move is 0.13–0.5% of price, and 0.12% of that is fees. Price touched
+1R, came back, and the stop filled at break-even minus the spread and the 3 s between checks. 9 of 11 trailed exits booked about −0.03R
each. The break-even covered the fees but not the stop's own slippage. **Fixed** (`TRAIL_SLIPPAGE`, below).

**Why the account loses anyway.** The trail is not the cause: the signals are. Over the last 6 months:

| Strategy | Symbol | Trail as live | No trail | Trail + slippage floor | Trail from 1.5R |
|---|---|---:|---:|---:|---:|
| ema_9_15 (5m) | BTC | −0.48R | −0.46R | −0.49R | −0.43R |
| ema_9_15 (5m) | ETH | −0.44R | −0.39R | −0.44R | −0.40R |
| supertrend (15m) | BTC | −0.18R | −0.11R | −0.19R | −0.11R |
| supertrend (15m) | ETH | −0.02R | −0.07R | −0.02R | −0.05R |

Every variant loses. A 2R target after 0.13% costs needs about 43% winners to break even; ema_9_15 wins
29–37%. This matches the earlier year-long tests (80 variants of the 9/15 cross, all negative) and the live
record. Only the 4h/1d trend rules have held up out of sample: `trend_4h_short` and `breakout_1d_long`,
both without the trail.

**What happens next on its own.** `trading/edge.py` sizes each strategy on its own closed trades: one
proven losing over 30+ trades gets nothing. ema_9_15 has 15 since the clean, so it will be cut after about
two more days of losses. Every database reset restarts that count.

## 2. Options: why nothing opened

**What the cycles showed** (12-15, BTC): the regime fitted only the bear call spread (score 100), which opened.
After that it held BTC's slot, then failed "edge at realised vol". The condor and butterfly scored 51–53 (the bar is 60), and the
YT strategies were outside their time windows. `yt_btc_multi_expiry` reached sizing but its one set risks ~7,
more than 0.5% of a ~1,000 account, so it can never open there.

**The root cause: what IV was compared with.** A seller's premium was measured against the *highest* of
four realised-volatility readings, a buyer's discount against the *lowest*. On the recorded chains, IV sat
between the two almost every time:

| | BTC | ETH | XAUT |
|---|---:|---:|---:|
| IV more than 4 pts above the highest reading (a seller's edge) | 4% | 4% | 22% |
| IV more than 4 pts below the lowest reading (a buyer's edge) | 1% | 1% | 0% |
| IV more than 5 pts above the HAR forecast | 28% | 69% | 67% |
| IV more than 5 pts below the HAR forecast | 15% | 11% | 0% |

Which reading is right? Predicting the next day's realised volatility, walk-forward (BTC / ETH):

| Estimate | Median estimate ÷ next day | Mean abs log error | Under the next day |
|---|---:|---:|---:|
| HAR forecast | 1.03 / 1.03 | 0.314 / 0.305 | 47% / 47% |
| 7-day | 1.08 / 1.11 | 0.312 / 0.313 | 39% / 39% |
| highest reading (seller's old reference) | 1.19 / 1.18 | 0.334 / 0.342 | 27% / 27% |
| lowest reading (buyer's old floor) | 0.90 / 0.90 | 0.357 / 0.342 | 63% / 60% |

The extremes were biased the way that refuses each side. The HAR forecast had the least error and no bias.

Then the server's chains of 5–15 Dec (2241 cycles), against the volatility that actually came to each expiry:

| Rule | Signals BTC / ETH / XAUT | Right (IV above / below what came) |
|---|---|---|
| Seller, old: IV above the highest reading | 4% / 6% / 15% | 33% / 38% / 38% |
| Seller, **new: IV above the forecast × 1.10** | 13% / 17% / 49% | **92% / 84% / 72%** |
| Buyer, old: IV below the lowest reading | 30% / 26% / 14% | 25% / 8% / 10% |
| Buyer, IV below the forecast × 0.90 | 55% / 45% / 41% | 24% / 13% / 36% |

**Changed**: a seller is measured against the forecast × 1.10 (`regime.RV_MARGIN`). A buyer stays measured
against the lowest reading, or the forecast × 0.90 when that is lower. No buyer rule was right more than a
third of the time, so a buyer is never let in more easily than before. With no forecast yet, both fall back to the extremes.

### Choosing the structure, the strikes and the expiry

The owner asked that the system decide for itself: a range → a range structure, one direction → that side,
and the expiry that pays most. Every seller structure was built at every expiry from 6 h to 7 days and every
short delta from 0.10 to 0.30, on every 30-minute cycle of 5–15 Dec (60,000 plans), and settled where the market went:

- **Choosing by regime did not hold.** In a "range" the condor made −0.03R (BTC) and −0.14R (ETH). In "trending up" the
  bull put spread, with the trend, made −0.17R / −0.16R while the bear call, against it, made +0.04R / +0.03R. The
  regime's direction did not call the next 1–3 days.
- **The desk's edge did.** On XAUT, plans passing every check made +0.07R at 0–2% edge, +0.09R at 2–5%,
  +0.19R at 5–10%, +0.31R above 10%. On BTC and ETH almost nothing passed "edge at realised vol", and what it
  refused lost (−0.13R a plan). The gate is right.

**Changed**: a strike-rule strategy (`OptionStrategy.search`: condor, butterfly, the four spreads) is built on
every expiry in its window (12 h to 7 days, was 12–60 h) and at every strike distance it searches. Of those passing every check
and `MIN_EDGE`, the one with the most expected per unit risked **per day held** is the one it offers. That one
function, `autotrader.best_plan`, is what the auto-trader trades and what the backtest replays.

Replayed on 5–15 Dec, old code → new:

| | Old | New |
|---|---|---|
| Sellers (condor, butterfly, credit spreads) | 2 trades, +0.13R | 5 trades, all won, +0.74R (XAUT) |
| Bull call spread | — | 4 trades, 3 won, +1.66R |
| Bear put spread | — | 4 trades, none won, −4.0R |
| Expiry hero | 5 trades, −2.16R | 4 trades, −1.16R |
| YT multi-expiry | 6 trades, −0.60R | 6 trades, −0.60R |

The debit spreads bet on direction, and direction is what the regime could not call. Together they lost 2.3R
while the sellers made 0.7R. They are on at the owner's request, every strategy is: `edge.py` cuts the size of
any one its own 30+ trades prove losing. The sellers make
small, frequent amounts; a single breach costs up to 1R. Eleven days in one market cannot prove that, so paper
and `edge.py` will. BTC and ETH options rarely pass after fees and the spread on one lot; XAUT passes most often.

| Scenario | Strategies, searched over expiry and strikes |
|---|---|
| Premium rich against the forecast, no strong move | iron condor, iron butterfly |
| Premium rich, one side | bull put spread, bear call spread |
| Options cheap, one side | bull call spread, bear put spread (direction unproven) |
| Last hours before a daily expiry, trending | expiry hero |
| Owner's YT rules | yt_btc_multi_expiry, yt_eth_daily_6leg, yt_btc_monthly_put_ratio |

## 3. What changed (code)

| Change | Where | Test |
|---|---|---|
| A trailed stop keeps at least half the best gain past break-even, then 1R behind once that keeps more (owner's rule; backtest: win rate 28→42% / 39→50%, about −0.02R a trade, within the noise) | `trading/service.py` `TRAIL_LOCK`, `backtest/perp.py` | `test_a_trailed_stop_keeps_half_the_best_gain_then_follows_one_r_behind`, `test_the_stop_trails_from_one_r…` |
| Trailed break-even also clears the stop's slippage (0.05%) | `trading/service.py` `TRAIL_SLIPPAGE`, `backtest/perp.py` | `test_a_trailed_break_even_clears_the_stops_own_slippage`, `test_the_trailed_break_even_covers_the_fees` |
| A seller judged against the HAR forecast × 1.10; a buyer never more easily than before | `options/regime.py` `references`, `trading/desk.py` | `test_the_forecast_centres_what_a_seller_and_a_buyer_are_judged_against` |
| Strike-rule strategies search every expiry 12 h–7 days and their strike distance; the most edge per day held wins | `strategies/base.py` `search`/`expiries`, `trading/autotrader.py` `best_plan`, `backtest/options.py` | `test_a_strategy_that_searches_may_trade_every_expiry…`, `test_the_auto_trader_searches_the_strike_distance…` |
| Bull call spread, bear put spread | `strategies/bull_call_spread.py`, `bear_put_spread.py` | `test_a_debit_spread_buys_near_the_money…`, `test_the_auto_trader_buys_a_debit_spread…` |
| `python -m app.review` | `app/review.py` | `tests/test_review.py` |

## 4. The routine

**Every day** (2 minutes), on the server:

```bash
ssh nj-studio
cd ~/Projects/Celery-Strategies-Analysis && docker compose exec backend python -m app.review --days 1
```

Read it in this order:
1. P&L and fees. Fees above a third of the loss means the strategy trades too small a move.
2. Per strategy: mean R by exit. A strategy whose stops outnumber its targets 3:1 has no edge, whatever the trail does.
3. "Best R" against "mean R" on trailed exits: best near 1 and mean near 0 is the trail working as designed.
4. Option cycles: what stopped each strategy. "score under the bar" means the market does not fit it. "edge"
   and "liquidity" mean it fits, but nothing pays after costs. Neither is a bug.

**Every week**: the Strategies page's record per strategy (trades, mean R, 95% range). At 30 trades it is
measured; `edge.py` cuts the proven losers by itself.

**Before any strategy or change goes on**: backtest it (`app.backtest.perp`/`options`), run the discovery
gate (`app.discovery.run`) for a perpetual, then paper. Never judge on a week of live results. 20 trades say
nothing either way.

**Do not reset the database to "start clean".** It wipes the record that cuts losers and sizes winners.

## 5. Decisions for the owner

1. **ema_9_15 and supertrend (15m)**: switch them off. Every test, over 6 months and over years, says they lose
   −0.1R to −0.5R a trade. Kept on, they cost about 10 a day in paper fees until `edge.py` cuts them.
2. **Account size for options**: at 1,000 and 0.5% risk, one lot must risk under 5. The spreads fit; the YT
   multi-leg sets (~7 a set) never will. Raise the paper balance or the risk % if those are to trade.
3. **Deploy**: this is local and uncommitted until you say so.

2026-12-15: at the owner's request every strategy in the code starts on (`default_on` is True for all),
ema_9_15, supertrend, the YT rules and the debit spreads included. The measured record decides their size.

## 6. 2026-12-18: the one-way option spreads chased the move

15-18 Dec on the server: 9 option entries, 2 won, −9.54 (−4R). Every one-way spread opened after its move: bear spreads
after −3.6% to −4.9% days, bull call spreads after +4.8% and +10.3% days (ETH, RSI 76), one bear put spread on a
direction of +0.06, on cheap IV alone. BTC and ETH were bought the same way in the same cycle twice.

Over a year of stored 15m bars a 24h move past 1.5 expected moves ran on over the next 16–48 h 42–54% of the time (ETH
42–44%). An hourly RSI past 70 ran on 42–47%, but under 30 it ran on 51–56%, so RSI is not used.

**Changed**:

| Rule | Where |
|---|---|
| No one-way spread after a 24h move past 1.5 expected moves its own way | `regime.chasing`, in the four spreads' `score` |
| A debit spread needs a direction of 0.3 in its favour | `regime.directionless`, bull call and bear put spreads |
| BTC and ETH hold one option structure betting each way per broker | `AutoTrader._room` (`view` bullish/bearish) |

Replayed on the server's chains of 5–18 Dec at Delta's live option fee (0.01% of notional, capped at 3.5% of premium;
the replay's default fee is 5x/3x that and refuses most plans): 31 trades −1.46R → 26 trades −0.04R (BTC −0.18 → +0.48,
ETH −0.68 → −0.92, XAUT −0.60 → +0.40). The BTC/ETH rule is not in the replay, which runs one underlying at a time.
Applied by hand to the 9 live entries it would have left 4 (−3.6 instead of −9.5).

What remains: the debit spreads still lost after the change (18 trades, −1.36R), and the credit spreads won all 9
(+1.31R). The direction they read (hourly EMA, 24h move, RSI) does not call the next 1–3 days, so a debit spread has no
edge to size up. Their record decides their size (`edge.py`).
