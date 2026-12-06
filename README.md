# hermes-quant

Single Docker Compose stack for a 24/7, single-account autonomous and Co-Pilot trading system.

## Architecture

| Service | Image | Responsibility |
|---|---|---|
| `mt5` | `ghcr.io/davindakhrisna/hermes-quant/mt5` | MetaTrader 5 under Wine + KasmVNC (`127.0.0.1:3000`) + `mt5linux` RPyC server (`127.0.0.1:8001`) |
| `bridge` | `ghcr.io/davindakhrisna/hermes-quant/bridge` | HTTP-to-RPyC proxy; sole MT5 client on the `execution` network |
| `core` | `ghcr.io/davindakhrisna/hermes-quant/core` | Go control plane: gateway, risk checks, sizing, order ledger, reconciliation, account guardrails, Telegram config store, HTTP API (no published port) |
| `brain` / `runner` / `news` | `ghcr.io/davindakhrisna/hermes-quant/brain` | Python strategy plane: backtest/WFO, live runner (Auto and Co-Pilot), postmortem classifier, phased RSI loop, macro/derivatives engine, ForexFactory/RSS news halt service |
| `postgres` / `backup` | `postgres:17-alpine` | Primary state store (`schema_migrations`) and verified daily `pg_dump` rotation (keeps 7) |
| `qdrant` | `qdrant/qdrant` (digest-pinned) | Vector memory for RSI trade postmortems and macro-regime history |
| `hermes` (`--profile hermes`) | `ghcr.io/nousresearch/hermes-agent:latest` | Agent gateway, chat UI, and Quant dashboard plugin (`/quant` on `127.0.0.1:9119`) |

Detailed module boundaries, invariants, and data flow: [`docs/codebase-map.md`](docs/codebase-map.md).

## Hard Invariants

1. Exactly one live workspace at a time (enforced by Postgres partial unique index and order gateway).
2. Workspace configuration is immutable; changes create a new draft workspace.
3. Account guardrails, live-order arming, workspace activation/deletion, and Telegram bot configuration are human-only (`CORE_ADMIN_TOKEN`); agent tools are read/propose-only on those paths.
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

## Execution Modes

### Autonomous mode (`auto`)

- Live order submission is disabled until enabled by a human in the Quant dashboard (`Orders armed`) or `POST /api/settings/live` with `CORE_ADMIN_TOKEN`.
- Position volume is always computed by `core` from account equity, risk budget, and stop-loss distance.
- Guardrails support account presets (`micro-cent`, `standard`, `prop-phase1`, `prop-phase2`, `prop-funded`) and custom overrides (`max_risk_pct`, `daily_dd_pct`, `weekly_dd_pct`, `kill_dd_pct`, `dd_mode`, `profit_target_pct`, `max_consec_losses`, `max_positions`).

### Co-Pilot mode (`copilot`)

- Never calls `/api/intents` or MT5 `order_send`; publishes sized manual trade setups to the `Co-Pilot` tab and delivers alerts through the operator's own Telegram bot.
- Requires one-time Telegram Bot setup and live verification (`Send test message`) in the **Co-Pilot** tab. Both `core` (`HTTP 400`) and `runner` fail closed and refuse Co-Pilot mode until Telegram is verified.
- Two-stage timing on `M5+` timeframes:
  - Stage 1 (`[PRE-ALERT]`): evaluates the forming bar ahead of candle close (`lead_seconds`, default 180s) with WIB/UTC timestamps and estimated lot, SL, and TP.
  - Stage 2 (`[CONFIRMED ENTRY]`): fires on candle close with final entry, SL, TP, volume, and WIB/UTC timestamps.
- Manual fills executed in MT5 are still synced by `core` for drawdown accounting and RSI sampling.

## Strategy & RSI Pipeline

- **Strategy families (`src/brain/strategies/`):** `donchian-breakout`, `mean-reversion`, `scalp-momentum`, `dv-zscore-regime`, `session-orb`, `atr-pullback`, `vwap-reversion`, `multi-tf-trend`.
- **Phased RSI ladder:** evaluates live workspace performance at `N = 15 -> 35 -> 75 -> 120 -> 160 -> 200` closed trades. Triggered cycles run walk-forward out-of-sample validation (`src/brain/backtest/`) with spread, commission, swap, and macro-bias parity before creating a new candidate draft workspace (`created_by = rsi-agent`).
- **News & Macro:** ForexFactory weekly calendar halts new entries around high-impact USD events; public RSS and derivatives/rates feeds compute advisory directional bias and volatility regime.
- **Agent tools & skills:** `src/tools-plugin` (`mt5_state`, `mt5_bars`, `mt5_place_order`, `mt5_positions`, `mt5_close`, `mt5_gate`, `mt5_halt`, `quant_backtest`) and read-only skills in `src/skills/` (`quant-doctrine`, `macro-regime-analyst`, `strategy-architect`, `risk-auditor`, `usd-instrument-playbooks`). BYOK model credentials belong in `data/hermes/config.yaml` and `data/hermes/.env`.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `CUSTOM_USER` | required | KasmVNC desktop and Hermes dashboard login |
| `PASSWORD` | required | KasmVNC desktop and Hermes dashboard password |
| `POSTGRES_PASSWORD` | required | Postgres password |
| `POSTGRES_USER` / `POSTGRES_DB` | `cloudquant` | Postgres user and database name |
| `CORE_ADMIN_TOKEN` | empty (dev) | Shared token required for human-only control-plane writes (`live`, `guardrails`, `workspaces`, `telegram`, `resume`) |
| `KILL_DD_PCT` | `20` | Peak-drawdown hard kill threshold |
| `BROKER_TZ_OFFSET_SECONDS` | `0` | Broker server offset from UTC in seconds (e.g. `0` for UTC, `7200`/`10800` for GMT+2/+3) |
| `HERMES_QUANT_{MT5,BRIDGE,CORE,BRAIN}_IMAGE` | `hermes-quant-*` | Override service images with pinned GHCR release tags |
| `HERMES_IMAGE` | `ghcr.io/nousresearch/hermes-agent:latest` | Hermes agent container image |

See [`.env.example`](.env.example) for the complete annotated template.

## Verification & Operations

```bash
# Static and unit test suites
cd src/core && go vet ./... && go test ./...
cd src/brain && ruff check . && python3 -m unittest discover -s tests -t .
python3 -m unittest discover -s src/tools-plugin -p "test_*.py"
docker compose --env-file .env.example config -q

# Runtime verification and operations
scripts/verify/verify.sh          # config, fail-loud env, loopback ports, health, plugin & theme
scripts/verify/security-check.sh  # untracked secrets, loopback only, pinned images, non-root
scripts/verify/check-theme.sh     # dashboard CSS token compliance
scripts/ops/health.sh             # container health, fresh metrics, bar recency
scripts/ops/watchdog.sh           # cron-friendly auto-restart for unhealthy services
scripts/ops/backup.sh             # on-demand verified pg_dump into backups/
scripts/ops/restore.sh <dump> <scratch_db>
```

## Documentation

- [`docs/codebase-map.md`](docs/codebase-map.md) — module boundaries, data flow, and architectural constraints
- [`docs/runbook.md`](docs/runbook.md) — operational incident procedures (stale feeds, halts, MT5 autotrading, RSI, backups, recovery)
- [`docs/production-readiness.md`](docs/production-readiness.md) — verification checklist and deployment boundary
