<p align="center">
  <img src="docs/logo.svg" alt="Hermes Quant logo" width="100" height="100">
</p>

<h1 align="center">Hermes Quant</h1>

<p align="center">Autonomous 24/7 trading desk for MetaTrader 5 on XAUUSD, USTEC and BTCUSD, with deterministic replay gates, strict risk controls and Hermes + DeepSeek research.</p>

<p align="center">
  <img src="docs/screenshots/quant-overview-light.png" alt="Hermes Quant dashboard in light theme" width="860"><br>
  <sub>Light theme</sub>
</p>
<p align="center">
  <img src="docs/screenshots/quant-overview-dark.png" alt="Hermes Quant dashboard in dark theme with an accent color" width="860"><br>
  <sub>Dark theme with a custom accent</sub>
</p>

The Quant dashboard inherits Hermes' active theme, so light/dark mode and accent color changes repaint it automatically.

## Highlights

- **One live workspace.** Postgres and the gateway enforce a single live slot; other instruments run as paper shadows. Configs are immutable except the UTC session window.
- **Replay gate and auto-promotion.** Drafts pass a 200-trade net-of-cost gate; a core worker promotes the best passing candidate. Live activation requires a flat account, armed trading and a non-`assist` mode.
- **Humans own risk.** Guardrails, live arming, activation and deletion stay behind `CORE_ADMIN_TOKEN` and the dashboard. The agent only reads, researches and proposes drafts.
- **Runtime broker facts.** Canonical symbols plus `symbol_info()`/`account_info()` make standard and cent accounts work without code changes. Everything is UTC; samples are measured in R.
- **Hermes-native UI.** Quant is a Hermes plugin proxying internally to `core`; `core` publishes no host port. A broker account change resets baselines, halts the account and locks live trading until a human reviews guardrails.

## Quick start

Requirements: Docker Engine + Compose v2.24, `linux/amd64`, 4 CPU, 16 GiB RAM, 20 GiB free disk, host tools `jq`, `curl`, `flock`, `find`, `date`, `timeout`, `python3`, `docker` access, and internet on first boot.

### Local build

```bash
cp .env.example .env
# set CUSTOM_USER, PASSWORD, POSTGRES_PASSWORD, CORE_ADMIN_TOKEN
# set HERMES_IMAGE to a release tag or digest (not :latest)
chmod 600 .env
bash scripts/ops/bootstrap-host.sh
docker compose --profile hermes up -d --build
```

If the Quant plugin is not listed after Hermes creates `data/hermes/config.yaml`, run `bash scripts/ops/ensure-hermes-plugins.sh`.

### Prebuilt GHCR images

```bash
export HERMES_QUANT_MT5_IMAGE=ghcr.io/davindakhrisna/hermes-quant/mt5:v1.1.0
export HERMES_QUANT_BRIDGE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/bridge:v1.1.0
export HERMES_QUANT_CORE_IMAGE=ghcr.io/davindakhrisna/hermes-quant/core:v1.1.0
export HERMES_QUANT_BRAIN_IMAGE=ghcr.io/davindakhrisna/hermes-quant/brain:v1.1.0
docker compose --profile hermes pull
docker compose --profile hermes up -d
```

### First run

1. Open the MT5 portal at `http://127.0.0.1:3000` and sign in to your broker (first boot takes 5–10 minutes). VNC is loopback-only, uses the password from `PASSWORD` (truncated to 8 chars); tunnel over SSH or set `MT5_ENABLE_VNC=0`.
2. For `TRADING_MODE=NORMAL`, enable **Algo Trading** in MT5. For `HERETIC`, orders go through the terminal GUI and Algo Trading can stay off.
3. Open `http://127.0.0.1:9119/#/quant` (or click **Quant** in the Hermes Webapp sidebar). Tabs: **Overview** (Overall All-Accounts vs specific MT5), **Trading**, **Strategies**, **AI & RSI**, **Accounts & Risk**.
4. In **Accounts & Risk**, click **Check Health** on each MT5 container (or `POST /api/mt5/instances/{slug}/health-check`) for a read-only dry-run: `NORMAL` checks RPyC, Algo Trading and `mt5.order_check`; `HERETIC` checks RPyC and `gui-agent`/`win-gui`/X11 readiness without placing orders.

A fresh database seeds three paper slots once symbols and M15 history are ready: BTCUSD (`donchian-breakout`), USTEC (`htf-trend-pullback`), XAUUSD (`dv-zscore-regime`); set `DEFAULT_PAPER_SLOTS=0` to disable. News refreshes every `NEWS_REFRESH_SECONDS` (default 1800) with persisted fallback. Run one Hermes container per `/opt/data` volume.

### Verify and operate

```bash
bash scripts/verify/verify.sh          # stack smoke
bash scripts/verify/security-check.sh  # static + container security checks
bash scripts/ops/health.sh             # one-line health probe
bash scripts/ops/backup.sh             # manual logical backup
```

MT5 RPyC is unpublished; host scheduling, alerts, backups and systemd units are in [`ops/README.md`](ops/README.md).

## Modes

**Order transport (`TRADING_MODE` in `.env`)**

- **`NORMAL` (default):** bridge calls MetaTrader5 `order_send` over RPyC.
- **`HERETIC`:** bridge drives the terminal via `mt5-gui-agent` (`win_gui.py`); the broker records manual orders. Any mismatch or timeout fails closed with no `order_send` fallback.

**Workspace execution mode (account guardrails)**

- **`auto`:** sizes positions and places orders only when live trading is armed by a human.
- **`full`:** places orders through the selected transport and sends the sized setup via Hermes WhatsApp.
- **`assist`:** never calls MT5 order endpoints; sends sized manual setups and alerts via Hermes WhatsApp.

## Documentation

- [Codebase map](docs/codebase-map.md): modules, data flow and architectural boundaries
- [Runbook](docs/runbook.md): incident procedures for halts, feeds, MT5, backups and recovery
- [Production readiness](docs/production-readiness.md): verification checklist and deployment boundary
- [Ops scheduling](ops/README.md): cron, systemd, alerts and backups
