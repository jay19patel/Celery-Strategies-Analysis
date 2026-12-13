# Going live

When a strategy may trade real money on Delta, and how the account gets there. Every number below
is read on the strategy's current `version` (a changed rule starts its record again).

## A strategy is ready when all of these hold

| Check | Bar | Where to read it |
|---|---|---|
| Trades | 100+ perpetual, or 50+ option, closed on paper | Strategies page, trades measured |
| Time | 8+ weeks on paper, including at least one up week and one down week | Analysis page, by week |
| Edge | the low end of the 95% range of R a trade is above zero, after fees and funding (verdict "positive", which also needs 5+ losses) | Strategies page badge |
| Profit factor | 1.3 or more after costs | Performance page, filtered to the strategy |
| Drawdown | 10R or less, deepest (the account's max drawdown over `risk_per_trade_pct`) | Performance page, max drawdown |
| Backtest | out-of-sample R has the same sign (perpetual: `app.backtest.perp`; long history: Master Backtester `mtf_lab`) | backtest report |
| Fills | paper slippage against the signal price no worse than 1.5x what the backtest assumed | Positions, entry vs reason |

A strategy that cannot be backtested (an option strategy without enough recorded chains) needs the paper record
alone to clear every bar, and twice the trades.

## The account is ready when

- [ ] Delta API key is trade-only (no withdrawal) and IP-whitelisted to the server.
- [ ] Keys were rotated after any copy of the database left the server; old database copies deleted.
- [ ] The dashboard PIN is not the default.
- [ ] Two weeks on Delta **demo** with `auto_delta` on and the same strategies: every position
      reconciled, every exchange stop placed, no structure left in `error`.
- [ ] `risk_per_trade_pct` 0.25 for the first 50 live trades; `daily_loss_limit_pct` 5 or less;
      `max_spread_pct` 12 or less; `max_lots` a fat-finger cap, not the sizing rule.
- [ ] Telegram notifications on, so a halt, a kill switch or an error reaches a phone.
- [ ] No "maximum number of running instances" skips of the guard on the System page for 48 hours.

## Rollout

1. Switch the strategy's `live` on, keep `auto_delta` on demo for two weeks.
2. Real money at 0.25% risk. The engine gives no size to anything not proven on paper.
3. After 50 live trades whose mean R sits inside the paper range, raise to 0.5%; after 100, to the
   paper risk. A live record outside the paper range: back to paper and find out why.
