# Evidence Matrix & USD Macro Transmission Reference

## Source Grade Rubric
- **S**: Official central bank/CPI/NFP print, Postgres trade/fill ledger, MT5 execution receipt.
- **A**: Live market-priced feed (Polymarket FOMC odds, Binance Futures OI/funding/taker, ForexFactory official schedule, reproducible WFO run).
- **B**: Multi-outlet financial press confirming a factual event (CNBC, MarketWatch, ForexLive, CoinDesk).
- **C**: Single commentary piece or directional opinion (NEVER `verdict=supported` alone).
- **D/E**: Stale snapshot (`stale=true` or past `expires_at`), social rumor, unanchored claim.

## Transmission Map (USD Pairs)
| Macro Driver | `USTEC` | `XAUUSD` | `BTCUSD` |
|---|---|---|---|
| **Dovish FOMC shift (`delta dec_25 > +0.05`)** | Risk-on tailwind (lower discount rate) | Bullish (lower real yields / weaker USD) | Liquidity tailwind — UNLESS `crowded_long` |
| **Hawkish FOMC / hot CPI surprise** | Bearish / high-vol gap risk | Bearish on real-yield spike (unless safe-haven shock) | Bearish liquidity drain; watch panic cascades |
| **VSI `extreme_panic` (`VSI > 2.0`)** | Block mean-reversion; widen stops or stand down | Expect spread blowout; avoid fading breakouts | Gap-breaker & panic-deceleration required |
| **BTC `crowded_long` (funding >= 0.05%, L/S > 1.6)** | N/A | N/A | Contrarian squeeze risk; tighten longs / filter chasing |
