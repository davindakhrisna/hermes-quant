# Hermes Quant

Single Docker Compose stack for a 24/7, single-account autonomous and Co-Pilot trading system.

## Hard Invariants

1. Exactly one live workspace at a time (enforced by Postgres partial unique index and order gateway).
2. Workspace configuration is immutable except the UTC trading session window, which can be edited in place from the dashboard; other changes create a new draft workspace.
3. Account guardrails, live-order arming, workspace activation/deletion, and WhatsApp/Hermes connection verification are human-only (`CORE_ADMIN_TOKEN`); agent tools are read/propose-only on those paths. A deterministic core worker may auto-activate a draft only after its shadow forward test passes the code gate.
4. Instrument metadata (`contract_size`, `tick_size`, `tick_value`, `volume_min/step/max`, swap, leverage) is read from MT5 at runtime; standard and cent accounts work without code changes.
5. All internal schedules, bars, orders, and fills are stored in UTC.
6. Performance samples and evaluation gates are measured in R-multiples.
7. `core` publishes no host port and makes no external internet calls.

## Requirements

- Docker Engine with Compose v2.24+
- `linux/amd64` host (MT5 runs under Wine)
- Internet access on first boot so the MT5 container initializes its Wine prefix under `./config`

## Quick Start

### Local build

```bash
cp .env.example .env
# set CUSTOM_USER, PASSWORD, POSTGRES_PASSWORD, CORE_ADMIN_TOKEN
chmod 600 .env
docker compose --profile hermes up -d --build
```

### Prebuilt GHCR images (VPS deployment)

Pin the published release images in `.env`:

```bash
HERMES_QUANT_MT5_IMAGE=ghcr.io/davindakhrisna/hermes-quant/mt5:v1.0.0
HERMES_QUANT_BRIDGE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/bridge:v1.0.0
HERMES_QUANT_CORE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/core:v1.0.0
HERMES_QUANT_BRAIN_IMAGE=ghcr.io/davindakhrisna/hermes-quant/brain:v1.0.0
```

Then pull and start the stack:

```bash
docker compose --profile hermes pull
docker compose --profile hermes up -d
```

### First-run MT5 login

1. Open `http://127.0.0.1:3000` (login: `CUSTOM_USER` / `PASSWORD`).
2. Sign in to your broker account in MetaTrader 5 (first boot takes 5 to 10 minutes to finish installing MT5).
3. Enable **Algo Trading** in the terminal if using Autonomous execution (otherwise MT5 returns retcode `10027`).
4. Open the Hermes Quant dashboard at `http://127.0.0.1:9119/quant`.

The Hermes container supervises both the gateway and dashboard (`HERMES_DASHBOARD=1`). Run only one Hermes container per `/opt/data` volume.

### Historical news calendar seed

The replay gate is fail-closed on historical news coverage. Fresh databases get
the pinned USD/All tier-1/2 ForexFactory calendar automatically from migration
`027_seed_news_calendar.sql` (13,067 events, coverage `2007-01-01` through
`2025-04-08`); no network fetch is needed at deploy time and existing volumes
receive it once via the normal migration runner.

To regenerate the embedded SQL from the pinned Hugging Face dataset (commit
`5cf3d34732b7995b3bc455139495257e64b2e1b4`, verified SHA-256):

```bash
python3 scripts/ops/build-news-seed.py            # downloads + verifies + rewrites migration
python3 scripts/ops/build-news-seed.py --csv path/to/forex_factory_cache.csv
```

Replay windows after `2025-04-08` still fail closed until a newer calendar
source is imported.

## Execution Modes

### Autonomous mode (`auto`)

- Live order submission is disabled until enabled by a human in the Quant dashboard (`Orders armed`) or `POST /api/settings/live` with `CORE_ADMIN_TOKEN`.
- Position volume is always computed by `core` from account equity, risk budget, and stop-loss distance.
- Guardrails support account presets (`micro-cent`, `standard`, `prop-phase1`, `prop-phase2`, `prop-funded`) and custom overrides (`max_risk_pct`, `daily_dd_pct`, `weekly_dd_pct`, `kill_dd_pct`, `dd_mode`, `profit_target_pct`, `max_consec_losses`, `max_positions`).

### Assist mode (`assist`)

- Never calls `/api/intents` or MT5 `order_send`; publishes sized manual trade setups to the `Assist / Full` panel and delivers `[ASSIST SIGNAL]` alerts through Hermes' built-in WhatsApp connection (`hermes send --to whatsapp`).
- Requires a live WhatsApp test through the Hermes connection (`Send test message`) in the **Modes & WhatsApp** tab. Both `core` (`HTTP 400`) and `runner` fail closed and refuse `assist`/`full` until Hermes WhatsApp is verified.
- Two-stage timing on `M5+` timeframes:
  - Stage 1 (`[PRE-ALERT]`): evaluates the forming bar ahead of candle close (`lead_seconds`, default 180s) with WIB/UTC timestamps and estimated lot, SL, and TP.
  - Stage 2 (`[ASSIST SIGNAL]` / `[SIGNAL]`): fires on candle close with final entry, SL, TP, volume, and WIB/UTC timestamps.
- Manual fills executed in MT5 are still synced by `core` for drawdown accounting and RSI sampling.

### Full mode (`full`)

- Runs autonomous execution like `auto`, and additionally sends WhatsApp `[SIGNAL]`, `[TRADE EXECUTED]`, and `[TRADE CLOSED]` notifications through Hermes' WhatsApp connection using a durable outbox (`notifications`).

## Strategy & RSI Pipeline

- **Strategy families (`src/brain/strategies/`):** `donchian-breakout`, `mean-reversion`, `scalp-momentum`, `dv-zscore-regime`, `session-orb`, `atr-pullback`, `vwap-reversion`, `multi-tf-trend`.
- **Phased RSI ladder:** evaluates live workspace performance at `N = 15 -> 35 -> 75 -> 120 -> 160 -> 200` closed trades. `N=15..34` is warning-only; actions require `N>=35` plus a 95% confidence bound. Triggered cycles run walk-forward out-of-sample validation (`src/brain/backtest/`) with spread, commission, swap, and macro-bias parity before creating a new candidate draft workspace (`created_by = rsi-agent`).
- **Shadow forward test:** every new draft gets a no-order forward test from its creation timestamp (warmup history allowed before creation, live spread/commission/swap, stop-first). A draft auto-migrates only after 200 forward trades pass the core gate; 60-day timeout or failure resumes the paused previous live workspace. Archived workspaces are terminal history (max 4); a distilled `falsification_lesson` Knowledge Card is saved before hard deletion, and exact configs can be cloned with lineage.
- **News & Macro:** ForexFactory weekly calendar halts new entries around high-impact USD events; public RSS and derivatives/rates feeds compute advisory directional bias and volatility regime.
- **Agent tools & skills:** `src/tools-plugin` (`mt5_state`, `mt5_bars`, `mt5_place_order`, `mt5_positions`, `mt5_close`, `mt5_gate`, `mt5_halt`, `quant_backtest`) and read-only skills in `src/skills/` (`quant-doctrine`, `macro-regime-analyst`, `strategy-architect`, `risk-auditor`, `usd-instrument-playbooks`). BYOK model credentials belong in `data/hermes/config.yaml` and `data/hermes/.env`.

## Documentation

- [`docs/codebase-map.md`](docs/codebase-map.md) — module boundaries, data flow, and architectural constraints
- [`docs/runbook.md`](docs/runbook.md) — operational incident procedures (stale feeds, halts, MT5 autotrading, RSI, backups, recovery)
- [`docs/production-readiness.md`](docs/production-readiness.md) — verification checklist and deployment boundary
