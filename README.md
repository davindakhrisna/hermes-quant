<p align="center">
  <img src="docs/logo.svg" alt="Hermes Quant logo" width="100" height="100">
</p>

<h1 align="center">Hermes Quant</h1>

<p align="center">Autonomous 24/7 trading desk for MetaTrader 5 on XAUUSD, USTEC and BTCUSD, with deterministic replay gates, strict risk controls and Hermes + DeepSeek research.</p>

<p align="center">
  <img src="docs/screenshots/quant-overview-light.png" alt="Hermes Quant dashboard in light theme" width="860">
  <br>
  <sub>Light theme</sub>
</p>

<p align="center">
  <img src="docs/screenshots/quant-overview-dark.png" alt="Hermes Quant dashboard in dark theme with an accent color" width="860">
  <br>
  <sub>Dark theme with a custom accent</sub>
</p>

The Quant dashboard inherits Hermes' active theme, so light/dark mode and accent color changes repaint it automatically.

## How it works

- **One live workspace at a time.** Postgres and the order gateway enforce a single live slot; other canonical instruments run as paper shadows. Workspace configs are immutable except the UTC session window, which a human can edit in place from the dashboard.
- **Replay gate and auto-promotion.** New drafts run a historical replay gate (200 trades, net-of-cost expectancy, profit factor, drawdown and recent-tail checks). A deterministic core worker promotes the best passing candidate; live activation happens only when the account is flat, trading is armed, and the execution mode is not `assist`. Legacy proposal promotion is disabled.
- **Humans own the risk controls.** Guardrails, live-order arming, manual activation and deletion stay behind `CORE_ADMIN_TOKEN` and the dashboard. The agent reads, researches and proposes drafts; it never enables live trading.
- **Canonical symbols.** Broker-specific symbols resolve through the canonical symbol table (`USTECm`, `XAUUSDm`, cent suffixes, and so on), so the strategy and risk planes never hardcode a broker suffix.
- **Runtime broker facts.** Contract size, tick value/size, swap and volume limits come from MT5 at runtime, so standard and cent accounts work without code changes.
- **Everything in UTC and R.** Schedules, bars, orders and fills are stored in UTC; performance is measured in R-multiples so position sizing changes never invalidate a sample.
- **Hermes-native UI.** The Quant dashboard is a Hermes plugin, inherits the active Hermes theme, and proxies to `core` internally. `core` publishes no host port.
- **Broker account identity.** The account row binds to the broker `login@server`. A broker account change (or an unbound legacy row with prior synced state) resets drawdown baselines, halts the account and locks live trading until a human reviews guardrails and re-arms it.

## Quick start

Requirements: Docker Engine + Compose v2.24, a `linux/amd64` host (MT5 runs under Wine), 4 CPU, 16 GiB RAM, 20 GiB free disk, host tools `jq`, `curl`, `flock`, `find`, `date`, `timeout`, `python3`, and internet access on first boot while MT5 initializes its Wine prefix. The operator user must be able to run `docker` (typically the `docker` group).

### Local build

```bash
cp .env.example .env
# set CUSTOM_USER, PASSWORD, POSTGRES_PASSWORD, CORE_ADMIN_TOKEN
# required for security-check: set HERMES_IMAGE to a release tag or digest (not :latest)
chmod 600 .env
bash scripts/ops/bootstrap-host.sh
docker compose --profile hermes up -d --build
```

`bootstrap-host.sh` creates `backups/`, `config/` and `data/hermes/` with the
`UID`/`GID` from `.env`, validates the compose config, and enables the Hermes
plugins if `data/hermes/config.yaml` already exists. Run
`bash scripts/ops/ensure-hermes-plugins.sh` after Hermes first creates that file
if the dashboard plugin is not yet enabled.

### Prebuilt GHCR images

```bash
export HERMES_QUANT_MT5_IMAGE=ghcr.io/davindakhrisna/hermes-quant/mt5:v1.0.0
export HERMES_QUANT_BRIDGE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/bridge:v1.0.0
export HERMES_QUANT_CORE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/core:v1.0.0
export HERMES_QUANT_BRAIN_IMAGE=ghcr.io/davindakhrisna/hermes-quant/brain:v1.0.0
docker compose --profile hermes pull
docker compose --profile hermes up -d
```

### First run

1. Open `http://127.0.0.1:3000` and sign in to your broker in MT5. First boot takes 5 to 10 minutes. The VNC desktop is loopback-only and protected by the VNC password derived from `PASSWORD` (VNC authentication truncates to 8 characters); tunnel over SSH, or set `MT5_ENABLE_VNC=0` on headless hosts. `CUSTOM_USER`/`PASSWORD` protect the Hermes dashboard.
2. For `TRADING_MODE=NORMAL`, enable **Algo Trading** in MT5 so `order_send` is accepted. For `TRADING_MODE=HERETIC`, orders are entered through the terminal GUI and Algo Trading can stay off.
3. Open the Quant dashboard at `http://127.0.0.1:9119/quant` (Hermes Webapp on port `HERMES_PORT`, default `9119`).
4. On a fresh database the core seeds three paper slots once canonical symbols and M15 history are ready: BTCUSD (`donchian-breakout`), USTEC (`htf-trend-pullback`) and XAUUSD (`dv-zscore-regime`), marked `auto_generated`. When a seeded slot fails its replay gate, the deterministic optimizer and RSI loop produce replacement candidates subject to the account gate and live-arming guardrails. Set `DEFAULT_PAPER_SLOTS=0` to disable the seed.
5. The news worker refreshes the live ForexFactory USD high/medium calendar on startup and every `NEWS_REFRESH_SECONDS` (default 1800), retries failed fetches after `NEWS_RETRY_SECONDS` (default 600), and atomically persists the latest good calendar in `/app/state/calendar.json` inside the `newsdata` volume. If the feed is unavailable it falls back to the persisted cache, then to the baked seed calendar.

Run only one Hermes container per `/opt/data` volume. The database ships with pinned news-calendar migrations; historical replay fails closed if a replay window has no news coverage.

### Verify and operate

```bash
bash scripts/verify/verify.sh          # stack smoke (requires .env and running stack)
bash scripts/verify/security-check.sh  # static + container security checks
bash scripts/ops/health.sh             # one-line health probe
bash scripts/ops/backup.sh             # manual logical backup
```

The MT5 RPyC port is not published to the host; `core` reaches `bridge` over an
internal control network and `mt5` is isolated on the execution network. Host
scheduling, alerts (`ALERT_WEBHOOK_URL`), backups and systemd units are
documented in [`ops/README.md`](ops/README.md).

## Order transport

`TRADING_MODE` selects how the bridge submits orders to MT5. The core gateway, risk checks, idempotency, canonical symbol mapping and sizing path are identical in both modes.

- **`NORMAL` (default).** The bridge calls the MetaTrader5 API (`order_send`) over RPyC in the `mt5` container. This is the existing behaviour.
- **`HERETIC`.** The bridge calls the `mt5-gui-agent` HTTP service running inside the `mt5` container on port `8091`. The agent delegates Order and Position dialog controls to `win_gui.py`, a persistent helper running inside Wine that sets the standard Edit controls with input messages, reads every value back before clicking the dialog's own Buy/Sell/Modify/Close button, and returns a precise result to the bridge. X11 input and OCR are used only to locate the position row and context menu for modify and close. The broker therefore records the trade as a manual client order. The bridge confirms the exact symbol, side, volume, SL and TP from `positions_get` (and the closing deal on close) before reporting a fill. Any mismatch, focus loss or timeout fails closed with no fallback to `order_send`.

```bash
# .env
TRADING_MODE=NORMAL    # or HERETIC
```

## Execution modes

Workspace execution mode is separate from `TRADING_MODE` and is set in the account guardrails.

- **Autonomous (`auto`)**: `core` sizes every position from equity, risk budget and stop distance, and places orders only when live trading is armed by a human.
- **Full (`full`)**: places orders through the selected order transport and also publishes the sized setup through Hermes WhatsApp.
- **Assist (`assist`)**: never calls MT5 order endpoints; publishes sized manual setups and sends alerts through Hermes WhatsApp.

## Stack

`mt5` (Wine terminal, mt5linux RPyC and GUI agent), `bridge` (MT5 HTTP/RPyC and HERETIC transport), `core` (Go gateway, risk, recorder, API), `brain` (Python research, replay, optimizer, RSI), `hermes` (agent and Webapp dashboard plugin), `postgres`, `qdrant`, `backup`

## Documentation

- [Codebase map](docs/codebase-map.md): modules, data flow and architectural boundaries
- [Runbook](docs/runbook.md): incident procedures for halts, feeds, MT5, backups and recovery
- [Production readiness](docs/production-readiness.md): verification checklist and deployment boundary
