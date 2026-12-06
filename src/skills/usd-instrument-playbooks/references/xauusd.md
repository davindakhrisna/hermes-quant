# XAUUSD Playbook (Spot Gold CFD)

## Microstructure & Session
- **Trading hours:** 24/5 (Mon–Fri), avoiding the broker daily maintenance rollover window (~`21:00–22:00 UTC`) where spreads blow out 5–10x and phantom stop-outs occur.
- **Peak liquidity:** London/NY overlap (`12:00–16:00 UTC`) delivers tightest `spread_to_atr`.
- **Swap & Weekend Gap:** Multi-day holds incur triple Wednesday rollover swap and 1–2% weekend geopolitical gap risk; bound holding duration with `max_hold_bars` or intraday sessions.

## Macro & Correlation Checklist
1. **Primary Drivers:** US real yields, DXY direction, and FOMC rate-cut expectations (`quant_macro_bias("XAUUSD")`).
2. **Correlation Drift Warning:** During geopolitical shocks, gold can rally *alongside* a stronger USD — never rely on static DXY inverse correlation without checking live VSI regime and price structure.
3. **Event Spikes:** CPI, NFP, and FOMC produce violent two-sided wicks on XAUUSD; ensure Lane A blackout + ATR cooldown protect entries.
