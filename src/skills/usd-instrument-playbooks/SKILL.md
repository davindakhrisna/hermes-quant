---
name: usd-instrument-playbooks
description: Instrument-specific microstructure, session, regime, and risk playbooks exclusively for our three USD instruments — BTCUSD, USTEC (NASDAQ CFD), and XAUUSD (Gold).
---

# USD Instrument Playbooks

We focus strictly on three liquid USD-denominated instruments reached via MT5 (`symbol_info()` always authoritative at runtime; never hardcode pip values or lot steps):

- **`BTCUSD`** (e.g. `BTCUSDm`, `BTCUSD.c`): Read [references/btcusd.md](references/btcusd.md)
- **`USTEC`** (e.g. `USTECm`, `NAS100`, `USTEC.c`): Read [references/ustec.md](references/ustec.md)
- **`XAUUSD`** (e.g. `XAUUSDm`, `XAUUSD.c`): Read [references/xauusd.md](references/xauusd.md)

Always inspect `quant_market_snapshot` and `quant_macro_bias` for the active instrument before citing any playbook rule.
