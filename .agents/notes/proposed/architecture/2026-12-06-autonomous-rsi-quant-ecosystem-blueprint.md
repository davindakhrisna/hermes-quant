# Agent Note: Autonomous RSI Quant Ecosystem Blueprint (Core, Brain, RAG/Macro, Guardrails & Hermes)

Status: proposed  
Date: 2026-12-06  
Scope: End-to-end architecture & codebase foundation for `hermes-quant` across USD pairs (`BTCUSD`, `USTEC`, `XAUUSD`), starting live verification on 24/7 `BTCUSD`.  
Supersedes/extends:
- `2026-12-05-harness-stack-and-gates.md` (retains all 10 hard invariants; expands from single-family Nasdaq-only grid loop to USD-pair autonomous RSI + Macro/RAG + modular Hermes skills)
- `2026-12-05-dsh-plugin-mechanics-for-hermes.md` (extends DSH extraction beyond plugin/authority mechanics into causal regime indicators, sandboxed strategy validation, structured knowledge cards, macro/positioning feeds, and analytical skills — adapted cleanly into Python/Go/Hermes without copying DSH's Cordis/Electron stack)

---

## 1. Problem Statement & Core Diagnosis

The stack infrastructure (`compose.yaml`, Go `core` control plane, Postgres invariants, MT5/Wine + `bridge`, isolated E2E, backups, and Hermes plugin hosting) is already production-hardened. However, the **intelligence, strategy, and execution-fidelity layers** currently lag behind the autonomous RSI vision:

1. **RSI is currently 0% agentic:** `src/brain/rsi.py` runs a 3–6 combo hardcoded grid search inside the *same* strategy family triggered by win-rate (`< target_wr`) across cross-workspace trades, while `src/brain/evaluator.py` (R-based gate) is dead code.
2. **RAG and Macro Bias are placeholders:** `src/brain/rag.py` uses a 128-dim SHA-256 word hash storing 4-token receipts (`"buy BTCUSDm -1.0R sl/tp"`); `src/brain/headlines.py` scores 3 RSS feeds with a 38-word lexicon and only `print()`s to stdout.
3. **Hermes agent is blind and shallow:** `src/skills/strategy-improver/SKILL.md` (38 lines) asks Hermes to inspect current strategy family/params and iterate, but `src/tools-plugin` exposes no workspace config, trade history, postmortems, OHLC features, macro bias, or draft-submission tools.
4. **Strategy expressiveness & backtest-live fidelity have critical gaps:** Only 3 hardcoded families (`map[string]float64 [0, 1000]`), zero post-entry trade management, raw-price equity/spread distortion on BTCUSD in `engine.py`, forming-bar (bar 0) repainting in `bridge.py`/`runner.py`, hardcoded `2R` TP & 30s sleep in `runner.py`, and non-resetting `day_pnl` in `core`.

This blueprint establishes the **complete target architecture** across five decoupled planes so every future iteration builds onto one coherent foundation.

---

## 2. Five-Plane System Architecture

All runtime services remain inside the single `compose.yaml` (Invariant #7). `core` publishes no host port (Invariant #10). Hermes is extended strictly via mounted plugins and skills, never forked (Invariant #9).

```text
+=============================================================================+
| PLANE 5: HUMAN AUTHORITY & OBSERVABILITY                                    |
| - Hermes Dashboard Plugin (src/dashboard -> /api/plugins/pnl/*)             |
| - Exclusively owns: allow_live, account_guardrails, workspace create/delete |
|   & draft->live activation (only when flat), manual halt/resume             |
| - Ops timers: watchdog, daily-summary, security-check, verified backups     |
+====================================+========================================+
                                     | Internal HTTP proxy -> http://core:8080
                                     v
+=============================================================================+
| PLANE 4: AUTONOMOUS AGENTIC RSI & COGNITIVE PLANE (Hermes — Zero Fork)      |
| - Mounted Skills Pack (src/skills/* -> /opt/data/skills/*:ro):              |
|     quant-doctrine, macro-regime-analyst, strategy-architect,               |
|     risk-auditor, usd-instrument-playbooks                                  |
| - Mounted Tools Plugin (src/tools-plugin -> /opt/data/plugins/mt5-tools:ro) |
| - Native Hermes cron + brain-triggered one-shot RSI sessions                |
| - Authority ceiling: READ all research/state, WRITE Knowledge Cards &       |
|   validated draft workspaces (via brain gate), emergency halt ONLY.         |
|   NEVER places discretionary orders, NEVER activates, NEVER resumes.        |
+====================================+========================================+
                                     | HTTP -> http://brain:8081 & http://core:8080
                                     v
+=============================================================================+
| PLANE 3: QUANT RESEARCH, STRATEGY, MACRO & HYBRID RAG PLANE (Python + Qdrant)|
| - brain (HTTP API + research kernel):                                       |
|     * Causal Indicator & Regime Engine (DV-ZScore/VSI, KDAS AVWAP, MTF)     |
|     * R-Based Backtest + Walk-Forward (WFO) + Multiple-Testing Gate         |
|     * Sandboxed 5-Fixture Strategy Validator (uptrend/down/flat/gap/short)  |
|     * Hybrid RAG (Postgres Knowledge Cards + Qdrant dense embeddings)       |
|     * Enriched Postmortem Classifier + R-Based Evaluator + RSI Orchestrator |
| - runner (24/7 deterministic signal & trade-management loop on closed bars) |
| - news (Lane A deterministic blackout + Lane B Macro/Positioning ingestion) |
+====================================+========================================+
                                     | HTTP -> http://core:8080 (NEVER bridge!)
                                     v
+=============================================================================+
| PLANE 2: DETERMINISTIC CONTROL & GUARDRAILS PLANE (Go core + Postgres)      |
| - Single writer for order intents, fills, trades, positions, halts, metrics |
| - Enforces ALL hard invariants in code + Postgres constraints/triggers:     |
|     * Exactly one live workspace (partial unique index + flat cut-over)     |
|     * Immutable workspace configs (DB trigger + config_hash uniqueness)     |
|     * Server-side R-sizing from runtime symbol_info() (fail-closed floor)   |
|     * Order Idempotency Ledger (unknown / confirmed / conflict)             |
|     * Nested DD breakers (session-boundary daily, weekly, review, kill)     |
|     * Consecutive stop-out breaker & stale-data/price-divergence freeze     |
|     * Trade management endpoint (POST /api/positions/{ticket}/modify)       |
+====================================+========================================+
                                     | HTTP -> http://bridge:8090
                                     v
+=============================================================================+
| PLANE 1: EXECUTION & MARKET DATA PLANE (bridge + mt5/Wine)                  |
| - bridge (only RPyC client): pooled/safe MT5 calls, closed-bar guarantee,   |
|   symbol_select, live tick, type_filling detection, order/close/modify,     |
|   UTC-normalized broker deal history                                        |
| - mt5 (Wine + terminal64 + mt5linux): Exness demo/live execution engine     |
+=============================================================================+
```

### Non-Negotiable Separation of Duties
- **Deterministic `runner` trades; Hermes thinks and evolves.** Live order entries and exits come strictly from reproducible, versioned strategies running in `runner.py` through `core`. Hermes never places discretionary trades during autonomous loops.
- **Prompts are never enforcement (Invariant #8).** Every risk limit, validation gate, freshness cutoff, and authority boundary exists as compiled Go / tested Python / Postgres code. Skills guide reasoning quality, never safety.
- **No external network coupling to `core`.** Only `news` (calendar/RSS/Polymarket/public derivatives) and `hermes` (BYOK LLM inference) talk to the internet.

---

## 3. Target Instrument Scope & Execution Fidelity Foundation

### 3.1 USD-Focused Canonical Instrument Profiles
All contract sizes, tick values, tick sizes, swaps, and lot steps come exclusively from MT5 `symbol_info()` and `account_info()` at runtime (Invariant #4). Broker-specific names (`BTCUSDm`, `USTECm`, `XAUUSDm`, cent variants `.c`) live per workspace.

| Canonical Tag | Market Schedule (UTC) | Day Reset Boundary | Primary News/Macro Drivers | Core Risk Characteristics |
|---|---|---|---|---|
| **`BTCUSD`** | 24/7 (`00:00–00:00`, no weekend close) | `00:00 UTC` (or workspace session start) | FOMC/CPI liquidity shocks, BTC funding/OI crowding, ETF/exchange news | High volatility, weekend thin liquidity, perp/spot divergence, crypto swap/spread |
| **`USTEC`** | Intraday configurable (e.g., `07:00–16:00` or `13:30–20:00` UTC), weekday only | Workspace `session_start_utc` | FOMC, CPI, NFP, PMI, US10Y/real yields, mega-cap risk sentiment | Cash-open volatility, overnight/weekend gaps, L1/L2 shock candles |
| **`XAUUSD`** | 24/5 (Mon–Fri, excluding broker daily maintenance close ~`21:00–22:00` UTC) | Workspace `session_start_utc` | Real yields, DXY, FOMC, CPI, NFP, geopolitical shocks | Correlation drift vs DXY/rates, daily rollover spread blowout, weekend gap |

### 3.2 Backtest–Live Parity Contract (Closing Current Fidelity Bugs)
A single deterministic execution model governs both offline evaluation (`engine.py`) and live execution (`runner.py`):

1. **Closed-Bar Evaluation Only:** `bridge.py` `/bars` defaults to `include_forming=false` (fetching `copy_rates_from_pos(symbol, tf, 1, count)` so index `-1` is always the latest **completed** candle). Intraday indicators lock prior-bar (`v-1`) parameters (adapted from DSH `dv-zscore.ts`) to guarantee zero repainting.
2. **Exact Timeframe Support:** Support `M1, M5, M15, M30, H1, H4, D1` in both `bridge.py` and `core` validation so multi-timeframe (HTF trend + LTF entry, e.g., `H4/H1 -> M5/M15`) and daily regime series (`D1` VSI/AVWAP) work natively.
3. **R-Multiple Backtest Engine (`engine.py`):**
   - Replace raw-price equity arithmetic (`equity += price_delta`) with true **R-multiple & risk-sized accounting** using runtime/fixture `symbol_info` (`tick_size`, `tick_value`, `contract_size`, `volume_min/step`, `commission`, `swap`).
   - Fix spread accounting: apply half-spread on entry and half-spread on exit (1.0x round-trip spread, never 1.5x), plus slippage in ticks and actual commission/swap in account currency converted cleanly into R.
   - Support realistic exits matching `runner.py`: broker SL/TP, optional breakeven move (`be_trigger_r`), optional ATR trailing stop (`trail_atr`), optional opposite-signal exit (`exit_on_reverse`), and max holding bars (`max_hold_bars`).
   - Preserve exact determinism: `sha256(canonical_config) + sha256(bars_window) -> bit-identical trade list & equity curve`.
4. **Live Runner Fidelity (`runner.py`):**
   - Honor `poll_seconds(workspace)` in the main sleep loop (M1 = 5s, M5 = 10s, M15+ = 30s).
   - Compute SL/TP from **live broker tick** (`Ask` for long, `Bid` for short) at signal confirmation, using the workspace's configured `reward_ratio` / strategy exit spec (never hardcoded `2R`).
   - Read per-trade risk from workspace/account guardrails (never hardcoded `RISK_PCT = 0.25`).
   - Run post-entry trade management cycle (breakeven move / trailing SL via `POST /api/positions/{ticket}/modify`, opposite-signal close if enabled by strategy spec).
5. **MT5 Bridge Reliability (`bridge.py`):**
   - Call `symbol_select(symbol, True)` before quotes/orders.
   - Populate `price` (current ask/bid), `deviation`, and broker-supported `type_filling` (`FOK`/`IOC`/`RETURN` probed from `symbol_info().filling_mode`) on every order and close.
   - Add `POST /modify` (`TRADE_ACTION_SLTP`) for breakeven/trailing SL updates.
   - Normalize `history_deals_get` query windows using MT5 server clock offset (or widen query window + filter by UTC-adjusted deal timestamp) so `monitor.go` never misses SL/TP closes due to broker timezone offset (GMT+2/+3).
   - Record real broker `profit`, `commission`, and `swap` from closed deals into `fills` and `trades` so recorded R-multiples reflect true net PnL.

---

## 4. Strategy Specification v2 & Causal Regime Engine

### 4.1 Overcoming the 3-Family Hardcoded Wall (Preserving Immutability)
Instead of locking `WorkspaceConfig.Params` to flat `map[string]float64 [0, 1000]` across 3 rigid families, introduce a **versioned, schema-validated `StrategySpec`** stored inside immutable `workspace_configs.params` (JSONB):

```json
{
  "schema_version": 2,
  "family": "dv-zscore-regime",
  "entry": {
    "er_period": 20,
    "min_window": 10,
    "max_window": 60,
    "z_base": 1.6,
    "vsi_power": 0.8,
    "htf_timeframe": "H1",
    "htf_ema_period": 50
  },
  "regime_filter": {
    "vsi_enabled": true,
    "block_regimes": ["extreme_panic"],
    "gap_breaker_atr": 3.0,
    "gap_freeze_bars": 3,
    "panic_decel_required": true,
    "macro_bias_mode": "filter_opposing",
    "macro_bias_threshold": 0.45
  },
  "exit": {
    "atr_period": 14,
    "stop_atr": 1.5,
    "reward_ratio": 1.8,
    "be_trigger_r": 1.0,
    "trail_atr": 0.0,
    "exit_on_reverse": false,
    "max_hold_bars": 48
  }
}
```

- **Backward compatible:** Existing v1 flat params (`fast`, `slow`, `lookback`, etc.) auto-normalize cleanly.
- **Validated at the control plane:** Go `core` validates `family` against an explicit registry, validates JSON schema bounds (allowing negative values where mathematically valid, booleans, enums, nested objects, bounded payload size <= 16KB), hashes canonical JSON into `config_hash`, and enforces DB immutability.

### 4.2 Strategy Family Roster (Adapted from DSH + Existing)
1. **`donchian-breakout`** — Breakout beyond N-bar channel with optional HTF EMA trend filter + fixed dead `exit_lookback` bug + optional VSI/macro gate.
2. **`mean-reversion`** — Z-score fade against rolling mean/Bollinger with VSI regime protection (never fades into `extreme_panic` trend cascades).
3. **`scalp-momentum`** — Fast/slow EMA momentum with ATR volatility floor, spread/cost filter, and MTF bias alignment (useful for fast BTCUSD M1/M5 testing).
4. **`dv-zscore-regime`** *(ported from DSH `packages/indicators/src/dv-zscore.ts`)* — Bi-directional (long & short) causal accumulation/reversion engine:
   - Kaufman Efficiency Ratio (`ER_t`) adaptive lookback `N_t ∈ [10, 60]` -> volume-weighted typical-price anchor (falls back to SMA if tick volume unreliable).
   - Dual-factor **Volatility Sentiment Index (`VSI = 0.5 * HV20/HV120 + 0.5 * NATR14/SMA120(NATR14)`)** classifying every bar into 4 regimes: `low_vol_freeze` (`<0.8`), `normal`, `overheated` (`>1.25`), `extreme_panic` (`>2.0` or `rAtr > 2.2`).
   - Dynamic entry threshold `theta_t = clamp(z_base * VSI^0.8, 0.75, 2.25)`.
   - Serial hard filters: **3-ATR gap breaker**, **regime-aware cooldown**, **panic deceleration** (`TR_t < TR_{t-1}` or favorable bar close position >= 0.30), and structured rejection-reason telemetry.
5. **`htf-trend-pullback`** — HTF (`H1`/`H4`) directional structure + KDAS Anchored VWAP (adapted from DSH `kdas.py`, anchored to major swing or macro event timestamps) + LTF pullback entry.

### 4.3 Sandboxed 5-Fixture Validator (Adapted from DSH `validate.ts`)
Before *any* candidate strategy config or custom rule mutation enters backtesting or promotion:
- Run deterministic synthetic tests on **5 canonical bar fixtures**: `uptrend`, `downtrend`, `flat`, `gap`, `short` (insufficient warmup bars).
- Assert: execution time `< 2s`, finite outputs (no `NaN`/`Inf`), exact bar alignment, valid signal domain `{-1, 0, 1}`, positive finite `stop_distance`, and **zero-lookahead invariance** (signal at bar `t` on `bars[:t+1]` equals signal at bar `t` on full `bars[:N]`).

---

## 5. Macro-Economic Bias Engine & Hybrid RAG Pipeline

### 5.1 Two-Lane News, Macro & Positioning Ingestion (`news` service)
All ingestion remains **zero-API-key by default**, UTC-native, and fail-loud on degraded health (never silently pretending stale data is fresh).

- **Lane A — Deterministic Event Blackout (`calendar` -> `core /api/halt`):**
  - Source: ForexFactory weekly JSON (15m cache, fallback static calendar) filtered to USD/All high & medium impact events.
  - **Persistence fix:** Store active news-halt state in Postgres (`halts` table already stores `source='news'`); on startup, `news_service.py` queries `core /api/state` so container restarts during a blackout never strand the account halted.
  - **Active volatility resume:** Pass live `atr_ratio` (`ATR5 / ATR20`) and `spread_ratio` (`spread / median_spread`) into `halt_state()` so post-event resume requires BOTH time elapsed (`+30m`) AND normalized volatility.
  - **Tiered action:** Tier 1 (`FOMC, CPI, NFP`) blocks entries T-120m (flatten T-15m only if configured/required); Tier 2 (`PMI, Retail Sales, Jobless Claims`) blocks new entries T-30m without force-liquidating healthy positions (requires a distinct `entry_halt` vs `full_halt` mode in `core`).

- **Lane B — Macro & Positioning Intelligence (Persisted, NEVER stdout-only):**
  1. **Polymarket FOMC Rate Path** *(adapted from DSH `connector-polymarket`)*: Zero-key Gamma API -> canonical buckets (`no_change`, `dec_25`, `dec_50plus`, `inc_25`), implied probabilities, snapshot delta (omit when no prior snapshot, never fake `0`), and explicit `observed_at_utc` + `stale` CDN flag. Directly drives USD liquidity/rate-expectation bias for `USTEC`, `XAUUSD`, and `BTCUSD`.
  2. **BTC Derivatives Positioning** *(adapted from DSH `kit-crypto/src/derivatives.ts`)*: Zero-key public Binance Futures / OKX endpoints -> Open Interest (OI) delta, Funding Rate, Global Long/Short ratio, Top Trader Whale ratio, Taker Buy/Sell volume ratio. Directly detects crypto crowding & squeeze regimes for `BTCUSD`.
  3. **Macro & Crypto News Feeds:** ForexLive, MarketWatch, CNBC, CoinDesk/The Block RSS — instead of a 38-word lexicon, feed deduplicated high-signal items into a scheduled Hermes `macro-regime-analyst` pass (or structured summarizer) that creates fact-checked **Knowledge Cards** with source grades (`S–E`).
  4. **Non-Forward-Filled UTC Auxiliary Alignment** *(from DSH `indicators/presets.ts`)*: When joining daily/event macro snapshots onto intraday bars for backtesting, attach each snapshot strictly by `effective_from_utc <= bar.open_time_utc < valid_until_utc` with **no backward leakage and no stale forward-fill past expiry**.

### 5.2 Structured Macro Bias Snapshot (Postgres Table `macro_bias_snapshots`)
```text
macro_bias_snapshots:
  id, instrument ('BTCUSD'|'USTEC'|'XAUUSD'),
  directional_bias FLOAT (-1.0 bearish .. +1.0 bullish),
  regime TEXT ('risk_on'|'risk_off'|'event_shock'|'range_bound'|'crowded_long'|'crowded_short'),
  vsi_regime TEXT ('low_vol_freeze'|'normal'|'overheated'|'extreme_panic'),
  confidence FLOAT (0.0..1.0),
  fomc_implied_json JSONB,
  derivatives_json JSONB,
  evidence_card_ids TEXT[],
  rationale TEXT,
  computed_at TIMESTAMPTZ,
  valid_until TIMESTAMPTZ
```
- **Fail-safe consumption:** If `now > valid_until` or no snapshot exists, macro bias degrades explicitly to `{bias: 0.0, confidence: 0.0, stale: true}` — strategies fall back to pure price/VSI rules (or block if workspace explicitly requires fresh macro confirmation), and Hermes logs an explicit coverage gap instead of guessing.

### 5.3 Hybrid RAG Pipeline (Postgres SSOT + Qdrant Dense Vectors)
Replaces the 128-dim SHA-256 bag-of-words hash in `src/brain/rag.py` with an **auditable, freshness-enforced Hybrid RAG** modeled on DSH's `packages/knowledge`:

- **Postgres Table `knowledge_cards` (Source of Truth):**
  - `card_id` (`kc_<uuid>`), `card_type` (`macro_event | market_regime | trade_postmortem | strategy_hypothesis | falsification_lesson`)
  - `title`, `summary`, `tickers TEXT[]` (`BTCUSD`, `USTEC`, `XAUUSD`, `USD`), `tags TEXT[]` (controlled taxonomy: `macro/fomc`, `macro/inflation`, `crypto/derivatives`, `regime/volatility`, `strategy/failure`, `execution/slippage`)
  - `source_url` (dedupe key), `source_grade` (`S | A | B | C | D | E`), `verdict` (`supported | contradicted | mixed | insufficient`)
  - `core_claims JSONB`, `fact_check JSONB` (`{verified: [], discrepancies: [], unverifiable: []}`), `takeaways JSONB`, `boundaries JSONB`, `related_ids TEXT[]`
  - `published_at TIMESTAMPTZ`, `expires_at TIMESTAMPTZ`, `status` (`active | retracted`), `retracted_reason TEXT`, `created_at`, `updated_at`
- **Qdrant Vector Index (`trading_knowledge_v2`):**
  - Embeds canonical card text (`title + summary + core_claims + takeaways + boundaries`) using a **deterministic local lightweight embedding model** (`fastembed` / ONNX `BAAI/bge-small-en-v1.5`, 384-dim, zero API key, runs locally inside `brain`).
  - Stores structured payload (`card_type`, `tickers`, `tags`, `status`, `source_grade`, `published_at_ts`, `expires_at_ts`) so every retrieval enforces **hard payload filters before vector ranking**.
- **Two-Stage Retrieval & Freshness Invariant:**
  1. **Filter stage (fail-closed):** `status == "active"`, matching `tickers`, `published_at_ts >= cutoff` (missing timestamp NEVER matches a freshness cutoff), and `expires_at_ts > now` for macro cards.
  2. **Hybrid score:** Semantic cosine similarity + controlled-tag boost + recency decay; returns concise summaries first (`summary` mode), with `get_card(card_id)` for full details to protect Hermes context window.
- **Retraction & Falsification SOP:**
  - When a `strategy_hypothesis` fails live R-gate or a `macro_event` narrative is contradicted by new official data: mark the original card `retracted` (updating Qdrant payload immediately & stripping dangling links) and auto-create a `falsification_lesson` card linking to the postmortem metrics. Future RSI cycles **always** query `falsification_lesson` cards first so the AI never cycles back into already-disproven strategy ideas.

---

## 6. Recursive Self-Improvement (RSI) Loop — End-to-End Autonomous Cycle

### 6.1 Deterministic Trigger & Anti-Spam Discipline
`rsi.py` stops using win-rate and cross-workspace trades. Instead, `evaluator.py` becomes the single deterministic trigger source, scoped strictly to `live_workspace_id`:

| Trigger Class | Condition (All Scoped to `live_workspace_id` Only) | Action |
|---|---|---|
| **Statistical Gate Failure** | `N >= workspace.min_sample` (prod default `200` or 8-week ceiling; fast demo/test tier configurable down to `30` with `validation_tier='fast_test'`) AND (`expectancy_r < target_e` OR `pf < 1.3` OR `last_50_r < 0`) | Start full 6-stage Agentic RSI cycle |
| **Drawdown / Regime Alarm** | Workspace drawdown >= `review_dd_pct` (`12%`) OR >= 3 consecutive `regime_shift` / `logic_bug` postmortems in last 10 trades | Start diagnostic RSI cycle |
| **Cooldown / Dedup Lock** | An `rsi_cycles` row already exists for `(live_workspace_id, trade_count)` OR within cooldown window (`>= 6h` or `< 10` new closed trades since last cycle) | Skip (no 5-minute spam loops!) |

### 6.2 The 6-Stage Closed-Loop RSI Pipeline

```text
[Stage 1: Enriched Postmortem] (Python, deterministic, per closed trade)
  Reads: trade R-multiple, actual commission/swap, entry/exit slippage_r,
         news_within_30m, vsi_regime_at_entry, macro_bias_at_entry, exit_reason.
  Outputs: 6-class SIL taxonomy (normal_variance | news_shock | liquidity_slippage
           | execution_error | regime_shift | logic_bug) -> Postgres + Qdrant card.
        │
        ▼  (Triggered ONLY when evaluator.py fires & cooldown clear)
[Stage 2: Context Packet Assembly] (Python, deterministic)
  Bundles: live workspace config + R-gate metrics + rolling DD + postmortem histogram
           + current MacroBiasSnapshot + top active macro cards + past falsification_lessons
           + recent OHLCV/VSI regime statistics (compressed, never raw bar dumps).
        │
        ▼
[Stage 3: Hermes Strategist Pass (`strategy-architect` skill)]
  Invokes Hermes with bounded turn/token budget & read/research tools ONLY.
  Produces structured JSON proposal pack (1–3 candidates):
    - 1-sentence falsifiable hypothesis + invalidation metric + counter-scenario
    - Evidence anchors (kc_ids, postmortem stats, macro snapshot timestamp, grade S–E)
    - Proposed StrategySpec v2 (can tune params, add regime/macro filter, change exits,
      or switch strategy family).
        │
        ▼
[Stage 4: Deterministic Sandbox + Walk-Forward + Multiple-Testing Gate] (Python `brain`)
  For every candidate:
    1. Schema validation + 5-fixture synthetic validator (uptrend/down/flat/gap/short,
       no-lookahead, finite, timeout < 2s).
    2. Walk-Forward Optimization/Validation (rolling 4-fold IS/OOS splits on recorded bars,
       R-based sizing, realistic spread/commission/swap, reproducible data+config hash).
    3. Side-by-side parity run vs current live workspace on IDENTICAL bars.
    4. Multiple-testing hurdle: adjusts required OOS expectancy upward by
       `penalty(cumulative_trials_tested_for_workspace)` to curb data-mining bias.
    5. Hard numeric pass bar:
       - total_oos_trades >= min_oos (e.g., >= 20 for M1/M5, >= 10 for M15+)
       - wfo_positive_folds >= 3/4 (75%) or >= 60%
       - oos_expectancy_r >= max(0.08, live_oos_expectancy_r + 0.05)
       - oos_profit_factor >= 1.25
       - oos_max_dd_r <= 10.0R
  Candidates failing Stage 4 are REJECTED in code and logged as `falsification_lesson`.
        │
        ▼  (Only surviving candidate(s))
[Stage 5: Independent Hermes Risk Audit (`risk-auditor` skill)]
  Clean separate Hermes session (adversarial persona, no authoring history).
  Audits surviving candidate against:
    - Evidence Contract (any unanchored claim or C/D/E-only support -> FAIL)
    - Instrument playbook & risk checklist (BTCUSD / USTEC / XAUUSD)
    - Overfitting / parameter-sensitivity cliff check (neighbor perturbation check)
    - Macro regime alignment & cost-drag sanity
  Must return explicit `verdict: "PASS"` (insufficient data -> FAIL).
        │
        ▼  (Only if Stage 4 AND Stage 5 both PASS)
[Stage 6: Promoted Draft Creation & Human Handoff]
  - `brain` creates immutable `draft` workspace (`created_by = 'rsi-agent'`) via `core`.
  - Saves `strategy_hypothesis` Knowledge Card + full audit trail in `rsi_cycles`.
  - Emits alert/webhook + surfaces side-by-side diff in Hermes Dashboard PnL tab.
  - HUMAN reviews and clicks Activate (requires flat account) to promote `draft -> live`.
```

---

## 7. Guardrails Matrix (Defense-in-Depth — Zero Prompt-Only Rules)

Every guardrail is enforced in code or Postgres. The table below explicitly maps both existing invariants and the new fixes required before serious live BTCUSD/USTEC/XAUUSD operation:

| Guardrail | Enforcement Layer | Failure Mode / Behavior | Current Gap Fixed |
|---|---|---|---|
| **Exactly one live workspace** | Postgres partial unique index `one_live_workspace` + Go `Activate` tx | Rejects 2nd live; requires `open_positions == 0` | Existing (verified) |
| **Immutable workspace config** | Postgres trigger `workspace_configs_no_update` + `UNIQUE(config_hash)` | `UPDATE` fails in DB; edits must clone | Existing (verified) |
| **Agent cannot write guardrails / live switch / resume** | `src/tools-plugin` omits tools + `core` API boundary + dashboard-only routes | Structurally impossible for agent to escalate | Add dashboard `/resume` & `/halt` routes |
| **Symbol lock per live workspace** | Go `gateway.PlaceIntent` | Rejects if `req.Symbol != live.BrokerSymbol` | **NEW FIX** (currently unchecked!) |
| **Daily DD breaker + trading-day reset** | Go `account.go` + `gateway.go` + `risk.go` | Resets `day_start_equity` AND `day_pnl = 0` at **workspace session start UTC** (not midnight, never unreset!) | **NEW FIX** (`day_pnl` never reset today!) |
| **Weekly & Peak Kill DD breakers** | Go `breakers.go` + `account.go` | Reads `weekly_dd_pct` and `kill_dd_pct` from Postgres `account_guardrails` (not hardcoded constants!) | **NEW FIX** (currently ignores DB columns!) |
| **Server-side R-sizing & floor guard** | Go `api.go` + `sizing.go` | Computes volume from runtime `symbol_info()`. If `computed < volumeMin` AND `risk(volumeMin) > max_risk_pct * 1.15`, **DENY** instead of silently over-risking! | **NEW FIX** (currently clamps UP blindly!) |
| **SL/TP directional sanity** | Go `api.go` / `gateway.go` | Buy requires `SL < Ask < TP`; Sell requires `SL > Bid > TP`; SL mandatory | **NEW FIX** (currently unchecked!) |
| **Cross-midnight & 24/7 session window** | Go `gateway.buildSession` + `risk.Session` | `00:00–00:00` = 24/7 allow; `22:00–02:00` correctly allows `01:00 UTC` via previous-day start check; optional weekday mask for `USTEC`/`XAUUSD` | **NEW FIX** (overnight broken today!) |
| **Order idempotency ledger** | Go `gateway.go` + Postgres `order_intents` | Same `intent_id` + same payload = cached receipt; mismatch = conflict; unknown = block until reconciled | Existing (fix `mt5_place_order` key if kept) |
| **Consecutive stop-out cooldown** *(from DSH `us-risk-checklist`)* | Go `risk.go` + Postgres `trades` | After `N` consecutive SL hits within current trading day (default `3`, configurable in `account_guardrails`), deny new entries until next session | **NEW GUARDRAIL** |
| **Stale-data & silent-divergence freeze** *(from DSH `bot-and-auto-trading`)* | Go `gateway.go` + `recorder.go` | Deny new entries if latest recorded bar age > `2 * timeframe` OR `bridge` tick age > `15s` OR broker equity sync failed > `90s` | **NEW GUARDRAIL** |
| **News blackout persistence & ownership** | Postgres `halts` + `news_service.py` | Restarting `news` recovers active halt from `core /api/state`; `resume` with wrong source returns `409`; requires ATR+spread normalization | **NEW FIX** (in-memory state lost on restart!) |
| **Candidate validation & WFO gate** | Python `brain` validator + `rsi.py` | Candidate cannot become draft without passing 5-fixture sandbox, WFO, parity & multiple-testing hurdle | **NEW GUARDRAIL** |

---

## 8. Mature Hermes Agent Ecosystem Design (Replacing Shallow `strategy-improver`)

### 8.1 Why Current `strategy-improver` (38 lines) Must Be Replaced
The current `src/skills/strategy-improver/SKILL.md` is a prototype:
- It has no structured diagnostic methodology (doesn't inspect postmortems, regime distribution, or falsification history).
- It has no Evidence Contract (LLM can fabricate confidence or cherry-pick a single 70/30 run).
- It has no macro/RAG integration.
- It mixes strategy authoring and risk auditing in one uncritical pass.
- It references live workspace family/params that Hermes currently has no tool to read.

### 8.2 Native Hermes Extension Layout (Zero Fork)
Mount a **modular 5-skill Quant Pack** alongside upgraded `mt5-tools` and `pnl` dashboard plugins in `compose.yaml`:

```text
src/skills/                              -> mounted :ro into /opt/data/skills/
├── quant-doctrine/
│   └── SKILL.md                         # Core operating law: Evidence Contract (S-E,
│                                        # 4-state verdict, anchors), Falsifiable Hypothesis
│                                        # + Two-Way Contingencies, R-multiple arithmetic,
│                                        # Anti-overfit & Retraction SOP.
├── macro-regime-analyst/
│   ├── SKILL.md                         # Synthesizes Polymarket FOMC + BTC derivatives +
│   │                                    # ForexFactory + RSS + Qdrant cards -> writes
│   │                                    # anchored MacroBiasSnapshot & KnowledgeCards.
│   └── references/
│       └── evidence-matrix.md           # Source grading (S-E) + expectation-vs-reality rules.
├── strategy-architect/
│   ├── SKILL.md                         # Replaces strategy-improver! Full RSI authoring SOP:
│   │                                    # Recall falsifications -> diagnose postmortems &
│   │                                    # regime -> hypothesize -> WFO & sensitivity test ->
│   │                                    # submit draft via quant_propose_draft.
│   └── references/
│       └── strategy-paradigms.md        # 5 paradigms, failure modes, 8-metric reading guide,
│                                        # DV-ZScore VSI regime & KDAS AVWAP usage.
├── risk-auditor/
│   └── SKILL.md                         # Adversarial independent audit pass: verifies
│                                        # Evidence Contract, WFO stability, param-cliff
│                                        # sensitivity, cost realism, instrument checklist ->
│                                        # strict PASS / FAIL verdict (insufficient = FAIL).
└── usd-instrument-playbooks/
    ├── SKILL.md                         # Routing index for our 3 USD instruments.
    └── references/
        ├── btcusd.md                    # 24/7, OI/funding/whale crowding, weekend liquidity,
        │                                # MTF D1->H4->H1, crypto CFD swap/spread traps.
        ├── ustec.md                     # US cash vs overnight, FOMC/CPI/NFP, 2-SL cooldown,
        │                                # rollover/gap risk.
        └── xauusd.md                    # DXY/real-yield drift, daily maintenance gap,
                                         # rollover spread blowout, event volatility.
```

*(Note: Keep `strategy-improver` removed or redirected once `strategy-architect` is wired and `scripts/agent-smoke.sh` is updated so there are no duplicate competing skills.)*

### 8.3 Upgraded Hermes Tools Plugin (`src/tools-plugin` -> `/opt/data/plugins/mt5-tools:ro`)
Every tool declared cleanly in BOTH `plugin.yaml` and `__init__.py` (eliminating current manifest drift). All data payloads are **compact & pre-aggregated** so Hermes never overflows its context window with raw arrays.

| Tool Name | Direction | Purpose & Safeguard |
|---|---|---|
| `quant_state` *(replaces/extends `mt5_state`)* | Read | Account equity, day/week/peak DD, halt status & owner, `allow_live`, live workspace summary, bridge/data freshness |
| `quant_workspace_live` | Read | Full immutable config of live workspace (`symbol`, `timeframe`, `session`, `family`, `StrategySpec v2`, `target_rr/wr`, `daily_dd_pct`) |
| `quant_workspaces` | Read | List draft/live/archived workspaces with `config_hash`, `created_by`, and gate summary |
| `quant_market_snapshot` *(replaces raw `mt5_bars`)* | Read | Compressed multi-timeframe market snapshot: live bid/ask/spread, `symbol_info`, latest N closed candles summary, ATR, VSI score & 4-regime state, ER/DV-ZScore, HTF EMA trend, KDAS AVWAP distance |
| `quant_gate` | Read | R-based evaluation gate scoped strictly to `live_workspace_id` (`N`, `expectancy_r`, `pf`, `max_dd_r`, `last_50_r`, `t_stat`, trigger status) |
| `quant_trades` | Read | Recent closed trades for `live_workspace_id` with R-multiple, actual commission/swap, slippage, holding bars, exit reason |
| `quant_postmortems` | Read | Aggregated 6-class SIL postmortem breakdown + recent detailed failures for `live_workspace_id` |
| `quant_macro_bias` | Read | Latest `MacroBiasSnapshot` for `BTCUSD`/`USTEC`/`XAUUSD`, Polymarket FOMC odds + delta, BTC derivatives positioning, upcoming T1/T2 calendar events |
| `quant_rag_search` | Read | Hybrid Qdrant+Postgres search over `KnowledgeCards` with mandatory `card_types`, `tickers`, and fail-closed `published_after` freshness filter (`summary` mode default) |
| `quant_rag_get` | Read | Fetch full `KnowledgeCard` by `card_id` |
| `quant_rag_ingest` | Controlled Write | Upsert fact-checked `KnowledgeCard` (enforces schema: `source_grade`, `verdict`, `fact_check`, `published_at`) |
| `quant_rag_retract` | Controlled Write | Retract falsified card + link mandatory `falsification_lesson` meta-card |
| `quant_backtest_wfo` | Read / Compute | Runs `brain` 5-fixture validator + reproducible R-based Walk-Forward backtest + parity diff vs live workspace + parameter-neighbor sensitivity check |
| `quant_propose_draft` | Controlled Write | Submits candidate `StrategySpec v2` + hypothesis/evidence pack to `brain`; `brain` re-runs Stage 4 deterministic WFO gate in code before calling `core` to create `draft` workspace |
| `mt5_positions` | Read | Currently open MT5 positions (read-only) |
| `mt5_halt` | Emergency Write | Places account-wide halt (`source='hermes-agent'`). **No `mt5_resume`, no `activate`, no `allow_live`, no discretionary `mt5_place_order` in autonomous RSI toolset.** |

### 8.4 Orchestration Between `brain`, `news`, and `hermes`
- **No direct host docker-exec hacks from inside containers:** Expose a clean internal trigger path — either:
  1. **Preferred:** Hermes native `cron` + `webhook`/gateway internal HTTP endpoint inside `hermes` container (reachable on compose network `http://hermes:9119` or dedicated internal webhook listener) so `brain` triggers an RSI run via authenticated internal HTTP call with `idempotency_key = rsi_cycle_id`.
  2. **Fallback:** Hermes native `cron` polls `GET http://brain:8081/rsi/pending` every 15m; if `brain` has a queued deterministic trigger packet, Hermes runs Stage 3 (`strategy-architect`) -> calls `quant_backtest_wfo` -> Stage 5 (`risk-auditor`) -> `quant_propose_draft`, and `brain` records completion in `rsi_cycles`. *(Zero container privileges needed, works with existing `hermes` container out of the box, respects `hermes pause`, and naturally enforces concurrency=1!)*
- **Recommended choice:** **Pull-based Hermes Cron -> `brain /rsi/pending` + `/macro/pending`**! Why:
  - Zero Docker socket mounting (huge security win).
  - Native Hermes `cron` (`data/hermes/cron/`) already runs inside `hermes-quant-hermes-1` with built-in locking (`executions.db`, `.jobs.lock`) and emergency `hermes pause`.
  - `brain` remains the deterministic state machine (`pending -> running -> promoted | rejected | failed`) with timeout recovery if Hermes crashes mid-turn.

### 8.5 Dashboard Plugin Upgrades (`src/dashboard`)
Keep the Hermes plugin contract (theme-neutral, proxy via `/api/plugins/pnl/*`, zero frontend metric computation) while closing UX gaps:
1. Add `POST /halt` and `POST /resume` proxy routes + explicit Halt banner showing halt `source` (`news`, `account-weekly`, `account-kill`, `hermes-agent`, `human`) and Human Resume control.
2. Fix workspace list visibility (`workspaces.length >= 1`, not `> 1`) so workspace #1 can be activated from UI.
3. Upgrade Create/Clone Workspace modal to select strategy family (`donchian-breakout`, `mean-reversion`, `scalp-momentum`, `dv-zscore-regime`, `htf-trend-pullback`), `StrategySpec v2` params, timeframe (`M1..D1`), and instrument tag (`BTCUSD`, `USTEC`, `XAUUSD`).
4. Add read-only tabs/cards for: **Open Positions**, **Macro Bias & VSI Regime**, **RSI Cycles & Promoted Drafts** (showing Hypothesis + WFO vs Live diff + Risk-Auditor verdict + one-click Activate when flat), and **Postmortem Summary**.

---

## 9. Target Codebase Structure

Preserves existing top-level directories and service boundaries (`AGENTS.md` Layout):

```text
src/
├── engine/                       # MT5 + Wine bootstrap (unchanged boundary)
├── bridge/
│   └── bridge.py                 # Closed bars default, symbol_select, type_filling,
│                                 # POST /modify, UTC-normalized deal history, M1..D1
├── core/
│   └── internal/
│       ├── store/migrations/     # 013_strategy_spec_v2.sql, 014_macro_knowledge.sql,
│       │                         # 015_guardrails_v2.sql (entry_halt, consec_sl, rsi_queue)
│       ├── gateway/              # Symbol check, StrategySpec v2 validation, cross-midnight
│       │                         # session fix, stale-data freeze, ModifyPosition
│       ├── account/              # Session-start day_pnl reset, DB-driven weekly/kill DD
│       ├── sizing/               # Fail-closed volumeMin risk check
│       ├── breakers/             # DB-driven thresholds + consecutive stop-out breaker
│       ├── monitor/              # Persist real broker profit/commission/swap into fills/trades
│       └── api/                  # Scoped workspace queries, /modify, /macro, /knowledge, /rsi
├── brain/
│   ├── indicators/               # Causal indicators: atr, ema, vwap/kdas, dv_zscore (VSI 4-regime)
│   ├── strategies/               # StrategySpec v2 registry + 5 families + 5-fixture validator
│   ├── backtest/                 # R-based engine (parity with runner), WFO, multiple-testing hurdle
│   ├── macro/                    # Polymarket FOMC, Binance/OKX BTC derivatives, ForexFactory,
│   │                             # RSS, MacroBiasSnapshot builder, UTC non-ffill aligner
│   ├── knowledge/                # Structured KnowledgeCard store + FastEmbed Qdrant RAG +
│   │                             # fail-closed freshness + Retraction SOP
│   ├── rsi/                      # Deterministic evaluator, enriched 6-class postmortem,
│   │                             # RSI queue state machine (/rsi/pending, /rsi/submit)
│   ├── runner.py                 # Closed-bar signal + trade management (BE/trail) + poll_seconds fix
│   ├── news_service.py           # Persisted Lane A halt + ATR resume + Lane B macro feeds
│   └── app.py                    # Brain HTTP API (backtest_wfo, macro, rag, rsi endpoints)
├── tools-plugin/                 # 16 compact Hermes tools (manifest + code 100% synced)
├── skills/                       # 5-skill Quant Pack mounted :ro into Hermes
└── dashboard/                    # Hermes PnL plugin (Resume/Halt, Drafts/RSI diff, Macro card)
```

---

## 10. Phased Delivery & Verification Roadmap (Starting on Live BTCUSD)

Each phase ships independently with unit tests, integration checks, and live BTCUSD demo verification before moving to the next phase.

### Phase 1 — Execution Fidelity, Guardrails & BTCUSD Live Readiness
- Bring up `mt5` (confirm Exness `BTCUSDm` login + Algo Trading) and rebuild `core` (deploying `a77b652`).
- Fix critical bugs in `core` & `bridge`:
  - `day_pnl` reset at session start UTC + DB-driven `weekly_dd_pct`/`kill_dd_pct`.
  - `PlaceIntent` symbol validation, SL/TP directional sanity, fail-closed `sizing.go` `volumeMin` check.
  - Cross-midnight & `00:00–00:00` 24/7 session fix (with winter/summer UTC DST tests).
  - `bridge.py`: `include_forming=false` default, `symbol_select`, `type_filling`, `price`/`deviation`, `M1..D1`, UTC-normalized deal history, `POST /modify`, real commission/swap recording.
- Fix critical bugs in `brain`:
  - R-based `engine.py` (standard + cent + BTCUSD fixtures, exact 1.0x spread, commission/swap, reproducibility & no-lookahead tests).
  - `runner.py`: closed bars only, live-tick SL/TP using configured `reward_ratio`, honor `poll_seconds` (M1=5s, M5=10s), honor guardrails risk%.
- **Gate:** `go test ./...`, Python `unittest` + `ruff`, `e2e-isolated.sh` green, live `BTCUSDm` demo orders open/monitor/close cleanly with exact net R recording.

### Phase 2 — Strategy Spec v2, `DV-ZScore` Regime Engine & Sandboxed Validator
- Migration `013`: `StrategySpec v2` JSONB validation in `core` + expanded family registry (`donchian-breakout`, `mean-reversion`, `scalp-momentum`, `dv-zscore-regime`, `htf-trend-pullback`).
- Port DSH `DV-ZScore` (Kaufman ER + dual-factor VSI 4-regime + 3-ATR gap breaker + panic deceleration + `v-1` anti-repaint) and KDAS Anchored VWAP to `src/brain/indicators/`.
- Build 5-fixture synthetic validator (`uptrend`, `downtrend`, `flat`, `gap`, `short`) + Walk-Forward (`WFO`) engine + multiple-testing penalty in `src/brain/backtest/`.
- Wire post-entry trade management (BE trigger & ATR trailing SL via `POST /api/positions/{ticket}/modify`) in `runner.py` with identical logic in `engine.py`.
- **Gate:** Reproducibility test, no-lookahead test, standard+cent+BTCUSD sizing tests, WFO benchmark on recorded `BTCUSDm` bars.

### Phase 3 — Macro Bias Engine & Hybrid Structured RAG
- Migration `014`: `macro_bias_snapshots` and `knowledge_cards` tables in Postgres; Qdrant collection `trading_knowledge_v2` with local dense embeddings (`fastembed`).
- Port Polymarket FOMC rate-path fetcher + Binance/OKX public BTC derivatives fetcher + persistent Lane A news blackout with ATR/spread normalization resume.
- Implement Hybrid RAG (`ingest`, `search` with fail-closed `published_after`/`expires_at`, `get`, `retract` + `falsification_lesson` auto-creation) and non-forward-filled UTC auxiliary alignment for backtesting.
- **Gate:** Unit tests for freshness fail-closed behavior, retraction edge cleanup, stale CDN handling, and live `BTCUSD` macro+derivatives snapshot populating Postgres+Qdrant.

### Phase 4 — Mature Hermes Ecosystem (5-Skill Pack, Upgraded Tools & Pull-Based Agentic RSI)
- Build and mount the 5-skill Quant Pack (`quant-doctrine`, `macro-regime-analyst`, `strategy-architect`, `risk-auditor`, `usd-instrument-playbooks`) in `src/skills/` and `compose.yaml`.
- Upgrade `src/tools-plugin` to the full 16-tool contract (synced with `plugin.yaml`, zero context-dumping, zero authority escalation).
- Wire `evaluator.py` (R-based, per-workspace), enriched 6-class `postmortem.py`, and the 6-stage RSI queue (`/rsi/pending`, `/rsi/submit`) driven by Hermes native `cron` (`strategy-architect` -> deterministic WFO gate -> `risk-auditor` -> `draft` workspace).
- Upgrade `src/dashboard` plugin (Halt/Resume controls, workspace #1 activation fix, `StrategySpec v2` creation, Macro Bias & RSI Draft diff panels).
- **Gate:** End-to-end autonomous RSI drill on `BTCUSDm`: seed/collect demo trades -> deterministic trigger fires -> Hermes `strategy-architect` diagnoses + runs WFO -> `risk-auditor` audits -> promoted `draft` appears in dashboard -> human activates when flat.

### Phase 5 — Multi-Instrument Verification (`USTEC`, `XAUUSD`) & 24h Soak
- Add fixture & live demo verification for `USTECm` and `XAUUSDm` when traditional markets open (session boundaries, DST winter/summer, rollover/gap handling, T1/T2 news blackout).
- Complete clean 24-hour soak (`scripts/soak.sh 1440`), configure `ALERT_WEBHOOK_URL`, and verify `security-check.sh` + `check-theme.sh`.

---

## 11. Alternatives Considered & Risks

### Alternatives Rejected
- **Porting DSH's Cordis/TypeScript runtime or long-only backtester:** Rejected. Violates our Go+Python+Hermes architecture, forces human-interactive approval UX, and its backtester lacks R-sizing, shorts, stops, and WFO.
- **Allowing Hermes to write arbitrary raw Python strategy files directly into `runner.py`:** Rejected for now. Parameterized & composable `StrategySpec v2` over validated building blocks (indicators, regime filters, macro gates, exit modules) delivers 90% of strategy expressiveness with zero arbitrary-code-execution risk in the live runner. Dynamic sandboxed Python codegen can be reconsidered only after Phase 5 with process-isolated sandboxing.
- **Allowing multiple simultaneous live workspaces (`BTCUSD` + `USTEC` + `XAUUSD` concurrently):** Rejected. Violates Hard Invariant #1 and mixes correlated margin/drawdown pools; multi-instrument exploration happens via `draft` workspaces + backtest/WFO while one chosen workspace trades live per account.

### Key Risks & Mitigations
1. **License hygiene (`dsh-trading-repo` is PolyForm Noncommercial 1.0.0):** Re-implement mathematical methods (Kaufman ER, VSI, AVWAP) and architectural patterns (Knowledge Card lifecycle, 5-fixture validator, Evidence Contract) cleanly from first principles in Python/Go/Markdown; do not copy-paste TS source files.
2. **LLM cost/latency spikes during RSI loops:** Enforce deterministic trigger cooldowns (`rsi_cycles`), compact pre-aggregated tool payloads, strict Hermes turn limits, and cheap/fast models for routine macro card curation vs stronger reasoning models for `strategy-architect`/`risk-auditor`.
3. **Fast-test overfitting on BTCUSD M1/M5:** M1/M5 gives rapid live execution feedback during development, but small sample noise is high. Explicitly tag workspaces with `validation_tier` (`fast_test` vs `production`) and require higher WFO fold consistency + multiple-testing penalty before trusting any draft for real capital.
4. **Local embedding footprint in `brain` container:** `fastembed` ONNX (`bge-small-en-v1.5`, ~130MB) adds modest RAM/image size; pin model revision and pre-cache in Docker build or mounted volume so `brain` never downloads weights at runtime.
