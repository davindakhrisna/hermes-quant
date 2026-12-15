# Feature Map

Maps user-facing and autonomous capabilities of **hermes-quant** to their
runtime services, primary modules, and verification suites.

## Stack Overview

Defined in [compose.yaml](../compose.yaml) (8 services total; `hermes` uses
`profiles: ["hermes"]`):

- `postgres` — Authoritative relational ledger (accounts, workspaces, bars, intents, fills, trades, postmortems, macro snapshots, knowledge cards, audit).
- `mt5` — Wine + MetaTrader 5 terminal + `mt5linux` RPyC server + noVNC (`Dockerfile`, `src/engine/`).
- `bridge` — Single HTTP-to-RPyC client talking to `mt5` (`src/bridge/bridge.py`).
- `core` — Go control plane: order gateway, risk sizing, breakers, recorder, account sync, position monitor, HTTP API (`src/core/`).
- `qdrant` — Vector index (`trading_knowledge_v2`) backing Hybrid RAG (`src/brain/knowledge/store.py`).
- `brain` — Python research/strategy/news/runner plane: HTTP backtest/WFO/RAG/RSI API (`src/brain/app.py`) plus supervised `runner` and `news` worker threads (`WorkerSupervisor`, fail-loud `/healthz`).
- `hermes` — Hermes agent + dashboard host (`nousresearch/hermes-agent:latest`), mounting `src/dashboard/`, `src/tools-plugin/`, and `src/skills/`.
- `backup` — Daily compressed `pg_dump` loop (`scripts/ops/backup-loop.sh`).

## Features by Capability

| Feature | Plane / Service | Primary Files | Verification |
|---|---|---|---|
| **MT5 Execution & Market Bridge** | `mt5`, `bridge` | `src/engine/entrypoint.sh`, `src/engine/start.sh`, `src/engine/healthcheck.sh`, `src/bridge/bridge.py` | `src/bridge/test_bridge.py` |
| **Single-Live Workspace & Immutability** | `core`, `postgres` | `src/core/internal/gateway/`, `src/core/internal/api/profiles.go`, `src/core/internal/store/` | `src/core/internal/gateway/*_test.go`, `src/core/internal/api/*_test.go` |
| **Order Gateway, Idempotency & Risk Sizing** | `core` | `src/core/internal/gateway/`, `src/core/internal/gate/`, `src/core/internal/risk/`, `src/core/internal/sizing/`, `src/core/internal/trade/` | `src/core/internal/{gateway,gate,risk,sizing,trade}/*_test.go` |
| **Account Sync, Breakers & Schedule Flatten** | `core` | `src/core/internal/account/account.go`, `src/core/internal/breakers/`, `src/core/internal/monitor/monitor.go`, `src/core/internal/recon/` | `src/core/internal/{account,breakers,recon}/*_test.go` |
| **Bar Recorder & Market Data Cache** | `core` | `src/core/internal/recorder/recorder.go`, `src/core/internal/market/` | `src/core/internal/market/*_test.go` |
| **Strategy Execution & Co-Pilot Signals** | `brain` (worker) | `src/brain/runner.py`, `src/brain/strategies/`, `src/brain/indicators/`, `src/brain/core_client.py` | `src/brain/tests/test_runner.py`, `test_polling.py`, `test_sizing.py`, `test_indicators.py`, `test_strategies_v2.py` |
| **News Blackouts, Volatility & Macro Feeds** | `brain` (worker) | `src/brain/news_service.py`, `src/brain/news.py`, `src/brain/news_feed.py`, `src/brain/headlines.py`, `src/brain/macro/` | `src/brain/tests/test_news.py`, `test_news_feed.py`, `test_headlines.py`, `test_macro.py` |
| **Backtest & Walk-Forward Optimization (WFO)** | `brain` (HTTP) | `src/brain/app.py`, `src/brain/backtest/`, `src/brain/engine.py`, `src/brain/evaluator.py`, `src/brain/strategies/validator.py` | `src/brain/tests/test_backtest_integrity.py`, `test_engine.py`, `test_evaluator.py`, `test_wfo.py`, `test_sandbox.py` |
| **Hybrid Knowledge RAG (Postgres + Qdrant)** | `brain`, `qdrant` | `src/brain/knowledge/store.py`, `cards.py`, `embedder.py`, `src/brain/rag.py` | `src/brain/tests/test_knowledge.py`, `test_rag.py` |
| **Postmortem & Self-Improvement (RSI) Loop** | `brain`, `hermes` | `src/brain/postmortem.py`, `src/brain/propose.py`, `src/brain/rsi/`, `src/brain/sil.py`, `scripts/agent/setup-cron.sh` | `src/brain/tests/test_postmortem.py`, `test_propose.py`, `test_rsi.py`, `test_rsi_orchestrator.py`, `test_sil.py` |
| **Worker Supervision & Health Reporting** | `brain` | `src/brain/app.py` (`WorkerSupervisor`, `/healthz`) | `src/brain/tests/test_worker_supervisor.py` |
| **Quant Dashboard Plugin (UI & Proxy)** | `hermes` | `src/dashboard/dashboard/plugin_api.py`, `src/dashboard/dashboard/dist/index.js`, `src/dashboard/dashboard/manifest.json` | `scripts/verify/check-theme.sh`, `scripts/verify/verify-plugin.sh` |
| **Agent Tools & Domain Skills** | `hermes` | `src/tools-plugin/__init__.py`, `src/tools-plugin/plugin.yaml`, `src/skills/{quant-doctrine,macro-regime-analyst,strategy-architect,risk-auditor,usd-instrument-playbooks}/` | `src/tools-plugin/test_tools.py`, `scripts/verify/agent-smoke.sh` |
| **Ops, Backups, Security & Smoke Verification** | host / `backup` | `scripts/ops/`, `scripts/verify/`, `scripts/test/unit.sh`, `ops/` | `Makefile` (`make test`), `scripts/verify/verify.sh`, `scripts/verify/security-check.sh` |
