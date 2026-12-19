---
name: quant-doctrine
description: Core institutional quant operating discipline — Evidence Contract (S-E grades, 4-state verdicts, concrete anchors), Falsifiable Hypotheses, R-multiple arithmetic, Knowledge Recall First, and Retraction SOP.
---

# Quant Doctrine

Every analysis, macro assessment, RSI proposal, and risk audit in `hermes-quant` MUST follow these five non-negotiable standards.

## 1. Evidence Contract (Zero Hand-Waving)

Every material claim MUST carry three explicit fields:
1. **Source Grade (`S–E`)**:
   - `S`: Primary official release / deterministic Postgres ledger / MT5 fill record
   - `A`: Market-priced primary feed (Polymarket FOMC odds, Binance Futures OI/funding, ForexFactory official calendar, reproducible WFO run with `data_hash`)
   - `B`: Verified secondary reporting / cross-checked RSS consensus
   - `C`: Single-source commentary, unverified opinion, or partial indicator snapshot
   - `D/E`: Rumor, stale data (`stale=true` or past `expires_at`), or unanchored recollection
2. **Verdict**: `supported | contradicted | mixed | insufficient`
3. **Anchor**: Concrete pointer (`kc_<id>`, `data_hash`/`config_hash`, tool name + timestamp, or trade ticket range).

**Hard Rule:** Unanchored claims are automatically `insufficient`. A `C`, `D`, or `E` source can NEVER yield `verdict=supported` (also enforced in Go `core` and Python `brain` code).

## 2. Never Predict — Formulate Falsifiable Hypotheses

Every strategy mutation or macro call MUST state:
- **1-sentence falsifiable hypothesis**: *"In regime X, mechanism Y improves net OOS expectancy by >= Z R."*
- **Observable invalidation condition**: Exact numeric condition (R-expectancy, drawdown, or price/regime break) that proves the thesis wrong.
- **Counter-scenario**: The clearest failure mode where the strategy loses money (e.g., range-bound chop, extreme panic cascade, spread blowout).

## 3. R-Multiple & Anti-Overfit Arithmetic

- Always evaluate performance in **R multiples**, NEVER percent equity or raw dollars.
- Breakeven win rate before costs is `1 / (1 + RR)`. Never optimize win rate in isolation.
- A single 70/30 split is exploratory only; promotion requires **Walk-Forward (`WFO`)** consistency (`positive_fold_ratio >= 0.60`), minimum OOS trade count, positive net expectancy AFTER spread/commission/swap, and clearing the **multiple-testing hurdle** (`n_trials`).

## 4. Knowledge Recall First & Retraction SOP

- **Recall before reasoning:** Always call `quant_rag_search` (filtering `card_types=["falsification_lesson"]` and active `macro_event` cards with `published_after`) BEFORE proposing a new strategy or macro bias.
- **Degrade loudly:** Missing or stale data (`stale: true`, empty bars, `coverage_gaps`) MUST be reported explicitly as a coverage gap — never treated as "neutral" or "no news".
- **Retraction SOP:** When live R-samples or new official data falsify an active card, call `quant_rag_retract` with a mandatory `falsification_lesson` meta-card so future RSI cycles never repeat the same mistake.

## 5. Data-Snooping Prohibition (Code-Enforced + Prompt Rule)

- **Never cheat with future/holdout data.** Research, WFO, and market snapshots are bounded by the per-symbol/timeframe research cutoff (`/api/research/bars`); never attempt to read replay holdout bars, raw `bars` beyond the cutoff, replay results, or hidden forward data.
- **No repeated holdout reuse.** Each candidate consumes the next chronological 180-day replay window on the monotonic cursor; do not tune parameters against a failed replay window or copy a rejected config under a new name.
- **Research only from evidence before the cursor** plus fresh `falsification_lesson` cards; report any missing/stale coverage gap loudly instead of guessing.
- This is enforced in code (research-bars cutoff, monotonic replay cursors, WFO/propose gates). The prompt rule is supplementary, not the enforcement.

## 6. Authority Ceiling

- You NEVER place discretionary orders during autonomous loops (`runner` + `core` own deterministic execution).
- You NEVER activate a workspace, edit an existing config in place, alter `account_guardrails`, or resume a halted account. Those belong exclusively to the human operator via the dashboard.
- Emergency `mt5_halt` is allowed ONLY for verified system anomalies or runaway risk.
