<p align="center">
  <img src="docs/logo.svg" alt="Hermes Quant logo" width="100" height="100">
</p>

<h1 align="center">Hermes Quant</h1>

<p align="center">Autonomous 24/7 trading desk for MetaTrader 5 — XAUUSD, USTEC and BTCUSD — with deterministic promotion gates, strict risk controls and Hermes + DeepSeek research.</p>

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

- **One live workspace at a time.** Postgres and the order gateway enforce a single live slot; other canonical symbols run as paper shadows.
- **Fast promotion with real proof.** New drafts run a historical replay gate immediately (200 trades, net-of-cost expectancy, profit factor, drawdown and recent-tail checks) — no waiting for a live forward test. Passing candidates can auto-promote and auto-go-live when `allow_live` is on and the account is flat.
- **Humans own the risk controls.** Guardrails, live-order arming, activation and deletion stay behind `CORE_ADMIN_TOKEN` and the dashboard. The agent reads, researches and proposes drafts; it never enables live trading.
- **Runtime broker facts.** Contract size, tick value/size, swap and volume limits are read from MT5, so standard and cent accounts work without code changes.
- **Everything in UTC and R.** Schedules, bars, orders and fills are UTC; performance is measured in R-multiples so position sizing changes never invalidate a sample.
- **Hermes-native UI.** The Quant dashboard is a Hermes plugin, inherits the active Hermes theme (light/dark and accent), and proxies to `core` internally. `core` publishes no host port.

## Quick start

Requirements: Docker Engine + Compose v2.24, a `linux/amd64` host (MT5 runs under Wine), and internet access on first boot while MT5 initializes its Wine prefix.

### Local build

```bash
cp .env.example .env
# set CUSTOM_USER, PASSWORD, POSTGRES_PASSWORD, CORE_ADMIN_TOKEN
chmod 600 .env
docker compose --profile hermes up -d --build
```

### Prebuilt GHCR images

```bash
HERMES_QUANT_MT5_IMAGE=ghcr.io/davindakhrisna/hermes-quant/mt5:v1.0.0
HERMES_QUANT_BRIDGE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/bridge:v1.0.0
HERMES_QUANT_CORE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/core:v1.0.0
HERMES_QUANT_BRAIN_IMAGE=ghcr.io/davindakhrisna/hermes-quant/brain:v1.0.0
docker compose --profile hermes pull
docker compose --profile hermes up -d
```

### First run

1. Open `http://127.0.0.1:3000` (login: `CUSTOM_USER` / `PASSWORD`) and sign in to your broker in MT5. First boot takes 5–10 minutes.
2. Enable **Algo Trading** in MT5 if you want autonomous execution.
3. Open the Quant dashboard at `http://127.0.0.1:9119/quant` (Hermes Webapp on port `HERMES_PORT`, default `9119`).

Run only one Hermes container per `/opt/data` volume. The database ships with pinned news-calendar migrations; historical replay fails closed if a replay window has no news coverage.

## Execution modes

- **Autonomous (`auto`)** — `core` sizes every position from equity, risk budget and stop distance, and only places orders when live trading is armed by a human.
- **Assist (`assist`)** — never calls MT5 order endpoints; publishes sized manual setups and sends alerts through Hermes WhatsApp.

## Stack

`mt5` (Wine terminal) · `bridge` (MT5 HTTP/RPyC) · `core` (Go gateway, risk, recorder, API) · `brain` (Python research, replay, optimizer, RSI) · `hermes` (agent + Webapp dashboard plugin) · `postgres` · `qdrant` · `backup`

## Documentation

- [Codebase map](docs/codebase-map.md) — modules, data flow and architectural boundaries
- [Runbook](docs/runbook.md) — incident procedures for halts, feeds, MT5, backups and recovery
- [Production readiness](docs/production-readiness.md) — verification checklist and deployment boundary
