# hermes-quant

Single Docker Compose stack that runs MetaTrader 5 under Wine, a Go control plane, a
Python research plane, and Hermes Agent with a PnL dashboard plugin.

## Requirements

- Docker with Compose v2.24 or newer
- x86_64/amd64 host, several GB of disk
- Network access during the first start (MT5, Mono and Python are installed inside the Wine prefix)

## Quick start

```bash
cp .env.example .env
# edit .env: CUSTOM_USER, PASSWORD, POSTGRES_PASSWORD, HERMES_DASHBOARD_PASSWORD
docker compose up -d --build
```

First start installs MT5 inside the container and takes 5 to 10 minutes.

```bash
docker compose logs -f mt5
docker compose ps
```

Log in to a broker account in the desktop at <http://127.0.0.1:3000> with the
`CUSTOM_USER` / `PASSWORD` values from `.env`. The RPyC bridge is only usable after
the terminal is logged in.

## Hermes profile

Hermes ships behind a compose profile and needs an image. Either build the upstream
source or set `HERMES_IMAGE` to a registry reference.

```bash
git clone --depth 1 https://github.com/NousResearch/hermes-agent vendor/hermes-agent
docker build -t hermes-agent vendor/hermes-agent
docker compose --profile hermes up -d
```

Dashboard: <http://127.0.0.1:9119>, credentials `HERMES_DASHBOARD_USER` /
`HERMES_DASHBOARD_PASSWORD`. The PnL tab comes from `src/dashboard` mounted at
`/opt/data/plugins/pnl`.

## Ports

| Port | Service | Bound to |
|---|---|---|
| 3000 | KasmVNC desktop | 127.0.0.1 |
| 8001 | mt5linux RPyC (no authentication) | 127.0.0.1 |
| 9119 | Hermes dashboard | 127.0.0.1 (profile `hermes`) |

Nothing is published publicly. A public reverse proxy belongs to the operator's own
compose project.

## Layout

```
compose.yaml        services: postgres, mt5, core, brain, hermes, hermes-dashboard
Dockerfile          MT5 engine image
src/engine/         Wine and MT5 bootstrap
src/core/           Go control plane: gateway, risk, store, API
src/brain/          Python: backtest engine, strategy, CLI
src/dashboard/      Hermes dashboard plugin (manifest, bundle, plugin API)
scripts/            verify.sh, e2e.sh, check-theme.sh
```

## Commands

```bash
docker compose up -d --build
docker compose --profile hermes up -d

cd src/core && go test ./...
cd src/brain && python -m unittest discover -s tests -t .

scripts/verify.sh        # config, fail-loud env, ports, health endpoints, theme check
scripts/e2e.sh           # workspace lifecycle; resets the local database
```

## Configuration

| Variable | Default | Description |
|---|---|---|
| `CUSTOM_USER` | required | Desktop login |
| `PASSWORD` | required | Desktop login |
| `POSTGRES_PASSWORD` | required | Local database |
| `HERMES_DASHBOARD_PASSWORD` | required for the profile | Dashboard login |
| `MT5_SERVER_PORT` | `8001` | RPyC bridge port |
| `ACCOUNT_EQUITY` | `10000` | Paper account seeded into the control plane |
| `HERMES_IMAGE` | upstream tag | Image used by the `hermes` profile |

## Security

- Port 8001 has no authentication and allows arbitrary Python execution inside the
  container. Keep it on loopback or a private network.
- `.env` is gitignored. `SCRATCHPAD.md` is gitignored and holds local credentials.
- `/config` holds the Wine prefix, broker session and MQL5 code; treat it as sensitive.

## License

MIT for this repository. KasmVNC base image components carry their own licenses.
