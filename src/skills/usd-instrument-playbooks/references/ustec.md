# USTEC Playbook (NASDAQ-100 Index CFD)

## Microstructure & Session
- **Trading hours:** Intraday UTC session (default `07:00–16:00 UTC` or US cash `13:30–20:00 UTC`, Mon–Fri). Trading-day boundary = `session_start_utc`.
- **Intraday discipline:** Closing positions before broker daily rollover keeps swap near zero and avoids overnight/weekend earnings and macro gaps.
- **Volatility profile:** US cash open (`13:30 UTC` summer / `14:30 UTC` winter — always verified in UTC) creates sharp initial range expansion followed by trend or mean-reversion regimes.

## Risk & Event Checklist
1. **Tier 1 Blackouts:** FOMC, CPI, NFP halt new entries T-120m through T+30m AND require normalized `ATR5 / ATR20 < 1.5` before resuming.
2. **Consecutive Stop-Out Protection:** After 2–3 consecutive stop-outs in one session, stop trading for the day (configured via `account_guardrails.max_consec_losses` in `core`).
3. **Macro Drivers:** Polymarket FOMC rate path (`rate_tilt`), real-yield shocks, and risk-on/risk-off regime shifts.
4. **Cent Accounts (`USTEC.c`):** Never assume contract size or tick value from symbol name; rely exclusively on runtime `symbol_info()`.
