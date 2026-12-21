# Strategy Paradigms, Failure Modes & Metric Reading Guide

## Six Verified Strategy Families (`StrategySpec v2`)

| Family | Best Market Regime | Core Failure Mode | Key Knobs |
|---|---|---|---|
| `donchian-breakout` | Trending / volatility expansion (`normal` or `overheated` VSI with directional trend) | Choppy range-bound fakeouts | `lookback`, `ema_period`, `exit.stop_atr`, `exit.trail_atr` |
| `mean-reversion` | Range-bound (`normal` or `low_vol_freeze` VSI) | Trending panic cascade (fading a train) | `period`, `z_entry`, `regime_filter.block_regimes` |
| `scalp-momentum` | Liquid high-activity sessions with tight `spread_to_atr < 0.15` | Spread/commission bleed on M1 chop | `fast`, `slow`, `min_atr_ratio`, `exit.be_trigger_r` |
| `dv-zscore-regime` | Mixed regimes needing adaptive lookback + volatility scaling | Persistent one-way macro shock without pullback | `er_period`, `min_window`, `max_window`, `z_base`, `vsi_power`, `regime_filter.gap_breaker_atr`, `regime_filter.panic_decel_required` |
| `htf-trend-pullback` | Established HTF trend pulling back to swing KDAS Anchored VWAP | Late-trend reversals / whip-saw around flat EMA | `trend_ema`, `swing_lookback`, `exit.be_trigger_r`, `exit.reward_ratio` |
| `technical-basic` | Trend + volume confirmation or stretched Bollinger/RSI reversal | Choppy ADX<25 whipsaw / volume-less drift | `ema_fast`, `ema_slow`, `adx_threshold`, `bb_window`, `rsi_period`, `obv_ma_period` |

## Standardized Metric Reading Checklist
- **OOS Trade Count (`total_oos_n`)**: `< 10` = statistically meaningless; reject.
- **OOS Expectancy (`oos_expectancy_r`)**: Must clear BOTH `live_oos_expectancy_r + 0.05R` AND the `multiple_testing_hurdle(n_trials)`.
- **Profit Factor (`oos_profit_factor`)**: Target `>= 1.25` OOS (`> 4.0` on tiny N is an overfit red flag, not excellence).
- **Fold Consistency (`positive_fold_ratio`)**: Must be `>= 0.60` (at least 3/4 folds positive) — a strategy profitable in only 1/4 folds is regime-lucky.
- **Max Drawdown in R (`oos_max_dd_r`)**: Must stay `<= 10.0R`.
- **Execution Friction**: Check `spread_to_atr`; tight stops (`stop_atr < 1.0`) on M1 BTCUSD often die from spread + funding/swap drag.
