# Codebase Map & Organization Standard

This document is the authoritative directory map for **hermes-quant**. Every new
module, script, skill, or note must live in its designated bucket below — do not
add flat top-level scripts or monolithic files to `src/brain/`.

## Top-Level Layout

```text
compose.yaml          Single runtime stack (all 8 services; never add a 2nd compose)
AGENTS.md             Hard invariants, commands, review & verification gates
docs/                 Operator guides & architectural standards (this map, runbook, readiness)
ops/                  Host systemd units & cron examples (watchdogs, daily summaries)
scripts/              Categorized host/CI shell tooling (4 strict buckets)
src/                  Application source code (6 planes)
.agents/              Decision notes ({proposed,implemented,rejected}/{class}/) & checkpoints
```

## `scripts/` Standard (4 Buckets — No Flat Root Scripts)

| Bucket | Responsibility | Scripts |
|---|---|---|
| `scripts/ops/` | Live operations, health, alerting, backups & restores | `health.sh`, `watchdog.sh`, `daily-summary.sh`, `alert.sh`, `backup.sh`, `backup-loop.sh`, `backup-healthcheck.sh`, `restore.sh`, `restore-live.sh`, `bootstrap-host.sh`, `ensure-hermes-plugins.sh` |
| `scripts/verify/` | Static, security, theme, plugin & agent smoke gates | `verify.sh`, `verify-plugin.sh`, `check-theme.sh`, `security-check.sh`, `agent-smoke.sh` |
| `scripts/test/` | E2E suites, offline unit runner, load tests & long-running soak harnesses | `unit.sh`, `e2e.sh`, `e2e-isolated.sh`, `e2e-safe.sh`, `loadtest.sh`, `loadtest-api.sh`, `loadtest-orders.sh`, `soak.sh` |
| `scripts/agent/` | One-shot Hermes CLI helpers | `agent.sh` |

Rule: Every script inside `scripts/<bucket>/` resolves the repo root via
`cd "$(dirname "${BASH_SOURCE[0]}")/../.."` and must pass `shellcheck`.

## `src/` Plane Boundaries

| Directory | Language | Responsibility & Internal Structure |
|---|---|---|
| `src/engine/` | Shell / Wine | MT5 terminal + `mt5linux` RPyC bootstrap (`start.sh`, `healthcheck.sh`). |
| `src/bridge/` | Python | Single RPyC client (`bridge.py` + `test_bridge.py`). Exposes closed-bar OHLCV, tick, symbol facts, deals, order, close, modify. |
| `src/core/` | Go | Control plane (`cmd/core/main.go` + `internal/{account,api,breakers,broker,gate,gateway,market,monitor,recon,recorder,risk,sizing,store,trade}`). Single order writer; enforces all hard invariants. |
| `src/brain/` | Python | Research, strategy, macro, RAG & runner plane. Thin top-level entrypoints (`app.py`, `runner.py`, `news_service.py`, `core_client.py`) backed by domain subpackages: |
| ↳ `src/brain/indicators/` | Python | Pure causal indicator & regime kernels (`dv_zscore.py`, `kdas.py`, `common.py`). Zero lookahead, zero network. |
| ↳ `src/brain/strategies/` | Python | `StrategySpec v2` parser, strategy family registry (`donchian-breakout`, `mean-reversion`, `scalp-momentum`, `dv-zscore-regime`, `htf-trend-pullback`, `technical-basic`), and 5-fixture sandbox validator (`validator.py`). |
| ↳ `src/brain/backtest/` | Python | R-based backtest engine (parity with `runner.py`), Walk-Forward (`wfo.py`) + multiple-testing hurdle. |
| ↳ `src/brain/macro/` | Python | *(Phase 3)* Zero-key macro & positioning feeds (Polymarket FOMC, Binance/OKX BTC derivatives, ForexFactory, RSS) + `MacroBiasSnapshot` builder. |
| ↳ `src/brain/knowledge/` | Python | *(Phase 3)* Structured Knowledge Cards + Qdrant dense vector RAG + freshness cutoffs + Retraction SOP. |
| ↳ `src/brain/rsi/` | Python | *(Phase 4)* R-based evaluator, enriched 6-class postmortem classifier, and pull-based RSI orchestration state machine. |
| `src/tools-plugin/` | Python | Hermes agent tools plugin mounted `:ro` at `/opt/data/plugins/mt5-tools`. Manifest (`plugin.yaml`) and code (`__init__.py`) must stay 100% synced. |
| `src/skills/` | Markdown | Hermes domain skills mounted `:ro` at `/opt/data/skills/`. Modular, single-responsibility skills with explicit references. |
| `src/dashboard/` | JS / Python | Hermes Quant dashboard plugin mounted `:ro` at `/opt/data/plugins/quant`. Theme-neutral; proxies internally to `core:8080`. |

## Boundary Rules

1. **No cross-plane shortcuts:** `brain` never imports or calls `bridge`; `dashboard` never computes metrics; `core` never makes external internet calls.
2. **Legacy compatibility shims:** When refactoring a flat module in `src/brain/` into a subpackage (e.g., `strategy.py` -> `strategies/`, `engine.py` -> `backtest/`), keep thin re-export shims until all callers and tests migrate cleanly.
3. **Every new package ships with unit tests** inside `src/brain/tests/`, `src/bridge/test_*.py`, or `src/core/internal/<pkg>/*_test.go`.
