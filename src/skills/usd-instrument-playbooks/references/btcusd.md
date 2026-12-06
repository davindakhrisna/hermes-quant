# BTCUSD Playbook (24/7 Crypto CFD)

## Microstructure & Session
- **Trading hours:** Continuous 24/7 (`session_start_utc: "00:00"`, `session_end_utc: "00:00"`). Trading day resets at `00:00 UTC`.
- **Weekend regime:** Saturday/Sunday liquidity is thinner; fake breakouts and wide spread spikes are more common. Prefer wider `stop_atr` (`>= 1.5`) or VSI/DV-ZScore filtering over ultra-tight M1 scalps.
- **Cost & Sizing trap:** High nominal price (~$70k–$100k+) means broker `volume_min` (`0.01` lot) on small equity with wide stops can exceed `max_risk_pct` — `core` denies such orders fail-closed. Account for crypto CFD overnight swap on multi-day holds (`max_hold_bars` helps cap swap drag).

## Multi-Timeframe & Positioning Checklist
1. **Trend & Structure:** Compare `ema20`, `ema50`, `ema200`, and `kdas_swing_low_avwap` / `kdas_swing_high_avwap`.
2. **Volatility Regime:** Read `dv_zscore.vsi` & `dv_zscore.regime`. Never fade `extreme_panic` without `panic_decel_required=true` and `gap_breaker_atr=3.0`.
3. **Derivatives Positioning (`quant_macro_bias("BTCUSD")`):**
   - `crowded_long` (funding >= +0.05% / 8h or L/S > 1.6): elevated long-liquidation cascade risk; avoid chasing late breakout longs.
   - `crowded_short` (funding <= -0.03% / 8h or L/S < 0.6): elevated short-squeeze risk.
4. **Macro Overlap:** BTCUSD correlates sharply with USD liquidity shocks (FOMC, CPI, NFP). Respect Lane A T1 blackouts.
