"""Every bound, threshold and rule of the discovery run, as one typed model. Defaults are the
conservative ones; `--config file.json` overrides any field."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Space(_Model):
    """One strategy template and the few values worth trying for each of its params. The values
    are chosen by a reason (a channel length a trader uses), not swept: every combination counts
    as a trial in the deflated Sharpe."""

    strategy: str
    underlyings: list[str] = ["BTC", "ETH"]
    grid: dict[str, list[Any]]


class Costs(_Model):
    cost_pct: float = Field(0.13, description="round trip, % of notional: fees both ways, GST and the spread")
    funding_pct: float = Field(0.01, description="per 8h held, % of notional")
    stop_slippage_pct: float = Field(0.05, description="how far past its trigger a stop fills, % of price")
    stress_multiple: float = Field(2.0, ge=1, description="the stress run multiplies all three by this")


class Regimes(_Model):
    vol_days: int = 20
    trend_days: int = 20
    rank_days: int = Field(365, description="the trailing window a volatility reading is ranked in")
    min_readings: int = 90
    high_vol_rank: float = 0.8
    low_vol_rank: float = 0.2
    trend_efficiency: float = Field(0.3, description="net move over the sum of daily moves at or above which a market trends")


class Gate(_Model):
    min_oos_trades: int = 30
    min_is_trades: int = 20
    min_oos_expectancy_r: float = 0.1
    min_oos_share_of_is: float = Field(0.5, description="out-of-sample R must keep this share of the in-sample R")
    min_stress_expectancy_r: float = 0.0
    min_profit_factor: float = 1.3
    min_sharpe: float = Field(0.1, description="per trade, in R")
    min_sortino: float = 0.15
    max_drawdown_r: float = 10.0
    max_cvar_loss_r: float = Field(1.5, description="the mean of the worst 5% of trades may lose at most this many R")
    outlier_trades: int = Field(2, description="the best this many trades are removed; what is left must still be positive")
    max_outlier_share: float = Field(0.5, description="the best `outlier_trades` may be at most this share of gross profit")
    min_positive_folds: int = Field(3, description="of 4 consecutive stretches of time")
    min_profitable_neighbours: float = Field(0.5, description="share of eligible in-sample combinations with a positive R")
    min_deflated_sharpe: float = 0.9


class Supervision(_Model):
    live_enabled: bool = Field(False, description="False: nothing is ever staged past PAPER_LIVE, only recommended")
    min_regime_trades: int = 5
    promote_trades: int = 30
    scale_trades: int = 60
    small_scale: float = 0.25
    scaled_scale: float = 1.0
    drawdown_multiple: float = Field(1.5, description="a live drawdown past this times the backtest's pauses the strategy")
    min_drawdown_r: float = Field(3.0, description="...and never earlier than this many R")
    loss_streak: int = 5
    pause_days: int = 14
    max_pauses: int = 2
    daily_loss_r: float = Field(3.0, description="every strategy stands down for the day after the book loses this many R")
    high_vol_throttle: float = 0.5
    max_open: int = 3


class DiscoveryConfig(_Model):
    seed: int = 7
    holdout_share: float = Field(0.3, gt=0, lt=0.6, description="the last share of time, never seen by the search")
    extra_trials: int = Field(0, ge=0, description="rules tried before this run: counted in the deflated Sharpe")
    costs: Costs = Costs()
    regimes: Regimes = Regimes()
    gate: Gate = Gate()
    supervision: Supervision = Supervision()
    spaces: list[Space] = [
        Space(strategy="breakout_1d_long", grid={"channel": [40, 55, 70], "stop_atr": [1.5, 2.0, 3.0], "reward_r": [3.0, 4.0, 6.0]}),
        Space(strategy="breakout_4h_long", grid={"channel": [40, 55, 70], "stop_atr": [1.5, 2.0, 3.0], "reward_r": [2.0, 3.0, 4.0]}),
        Space(strategy="trend_4h_short", grid={"stop_atr": [1.5, 2.0, 3.0], "reward_r": [3.0, 5.0, 8.0]}),
    ]
