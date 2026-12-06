# hermes-quant

One Docker Compose stack for a 24/7, single-account trading system:

- MT5 under Wine as the execution engine (demo or live account)
- Go control plane: risk, ordering, ledger, reconciliation, HTTP API
- Python research plane: strategies, backtests, postmortems, proposals, news
- Hermes agent with a dashboard plugin for PnL, gate, proposals and workspaces

Exactly one workspace is live at a time. Configuration is immutable; change means
cloning a workspace. The live-trading switch is a dashboard setting, not an
environment variable.

## Requirements

- Docker with Compose v2.24 or newer
- x86_64/amd64 host with several GB of disk
- Network access on first start (MT5, Mono and Python are installed in the Wine prefix)

## Quick start

```bash
cp .env.example .env
# set CUSTOM_USER, PASSWORD, POSTGRES_PASSWORD
docker compose up -d --build
```

The first start installs MT5 and takes 5 to 10 minutes.

```bash
docker compose logs -f mt5
docker compose ps
```

Log in to the broker account in the desktop at <http://127.0.0.1:3000> using
`CUSTOM_USER` / `PASSWORD`. The RPyC bridge only works after the terminal is
logged in. Enable **Algo Trading** in the terminal once; the order path returns
retcode 10027 until it is on.

## Hermes profile

```bash
git clone --depth 1 https://github.com/NousResearch/hermes-agent vendor/hermes-agent
docker build -t hermes-agent vendor/hermes-agent
docker compose --profile hermes up -d
```

Dashboard: <http://127.0.0.1:9119>. It uses the same `CUSTOM_USER` / `PASSWORD`
as the desktop; there is no separate dashboard credential. The Quant tab is the
plugin in `src/dashboard` mounted at `/opt/data/plugins/quant`.

The dashboard is supervised inside the same container as the gateway
(`HERMES_DASHBOARD=1`). Run exactly one Hermes container per `/opt/data`
volume: a second container on the same home fights over the runtime profile
lock, and the chat sidecar then reconnects forever.

## Live trading switch

Live execution is off until a human enables it in the dashboard (Quant tab) or

```bash
curl -X POST -H 'Content-Type: application/json' -d '{"allow":true}' \
  http://core:8080/api/settings/live   # from inside the compose network only
```

The agent has no tool to enable it and cannot clear a manual halt. Order volume is
never taken from the caller: the control plane derives it from equity, the risk
percentage and the stop distance, so the runner and the agent obey the same
budget.

## Strategies

Three families are available to a workspace, chosen by `strategy_family`:

| Family | Logic | Typical timeframe |
|---|---|---|
| `donchian-breakout` | close beyond the N-bar range, optional EMA trend filter | M15 |
| `mean-reversion` | fade a close z standard deviations from its mean | M5 to H1 |
| `scalp-momentum` | fast/slow EMA crossover with an ATR stop | M1, M5 |

The runner polls every 30 seconds by default, 10 seconds on M5 and 5 seconds on
M1, or as `params.poll_seconds` demands (capped at 60). A scalping workspace
therefore reacts to each M1 close within a few seconds. The proposal generator
adds the scalp grid only for M1 and M5 workspaces.

## Recursive self improvement

Qdrant runs in the stack. When the live workspace has at least 30 closed trades
and its win rate is below the configured target, the RSI loop stores the recent
outcomes as vectors, retrieves similar contexts, evaluates a small parameter
grid, and creates a promoted draft workspace (`created_by = rsi-agent`) with the
best candidate, and only promotes it after an offline sandbox comparison shows
the candidate is not worse than the live configuration on the same bars. No
human approval is involved in promotion. A human only turns
live trading on or off and adds, deletes or activates workspaces; configuration
is never edited in place.

## Agent tools

`scripts/agent/agent.sh "use mt5_state and report the equity"` runs a one-shot query as
the runtime user. Tools: `mt5_state`, `mt5_bars`, `mt5_place_order` (stop loss
required), `mt5_positions`, `mt5_close`, `mt5_gate`, `mt5_halt`, and
`quant_backtest` (read-only metrics from recorded bars). There is no resume tool.
The `strategy-improver` skill ships in `src/skills` and is mounted for the agent.

BYOK lives in `data/hermes/config.yaml` (provider block) and `data/hermes/.env`
(API token). Nothing is required in the repository's `.env` for the model.

## News

- Lane A (deterministic halt): ForexFactory weekly calendar, no API key,
  cached for 15 minutes, filtered to USD and multi-currency events
- Lane B (advisory bias): public RSS from ForexLive, MarketWatch and CNBC,
  scored by a fixed lexicon; it never halts and never gates an order

No paid feed and no personal API key is required for either lane.

## Scripts

```bash
scripts/verify/verify.sh        # config, fail-loud env, loopback ports, health, theme
E2E_CONFIRM=yes scripts/test/e2e-isolated.sh   # full lifecycle on a scratch database
scripts/ops/backup.sh        # pg_dump into backups/, keeps seven dumps
scripts/agent/agent.sh "..."   # one-shot Hermes query
scripts/verify/check-theme.sh   # dashboard plugin carries no palette
```

Tests:

```bash
cd src/core && go test ./...
cd src/brain && python -m unittest discover -s tests -t .
```

## Control plane API (internal network only)

| Endpoint | Purpose |
|---|---|
| `GET /api/state` | live workspace, equity, day PnL, halted, gate progress |
| `GET /api/metrics` | health snapshot for external checks (no port exposure) |
| `GET /api/workspaces` / `POST /api/workspaces` | list and create drafts |
| `POST /api/workspaces/{id}/activate` | promote a draft; requires flat account |
| `POST /api/intents` | order intent; SL required, volume derived |
| `POST /api/positions/{ticket}/close` | close and record the trade with its R |
| `GET /api/trades` | closed trades with PnL and R |
| `GET /api/gate` | promotion verdict from the live sample |
| `GET /api/postmortems` | one classification per closed trade |
| `GET /api/proposals` / `POST .../promote` / `.../reject` | legacy quarantined candidates (RSI promotes separately) |
| `POST /api/halt` / `POST /api/resume` | halt by source; news cannot clear manual |
| `GET /api/reconciliation` | fills versus broker deals |
| `GET /api/symbol`, `GET /api/price`, `GET /api/deals` | runtime broker facts |

## Configuration

| Variable | Default | Description |
|---|---|---|
| `CUSTOM_USER` | required | Desktop and dashboard login |
| `PASSWORD` | required | Desktop and dashboard login |
| `POSTGRES_PASSWORD` | required | Local database |
| `POSTGRES_USER` / `POSTGRES_DB` | `cloudquant` | Database names |
| `KILL_DD_PCT` | `20` | Peak drawdown hard kill |
| `BACKUP_DIR` | `backups` | Host directory for dumps |
| `ACCOUNT_EQUITY` | `10000` | Seed equity before the first broker sync |
| `MT5_SERVER_PORT` | `8001` | RPyC bridge port |
| `HERMES_IMAGE` | upstream tag | Image used by the `hermes` profile |

Everything else has a code default. There is no paper mode: every accepted intent
executes on the MT5 account (demo or live).

## Operations

- Backups: the `backup` service dumps the database daily into `backups/` and keeps
  seven files only after `gzip -t` confirms the dump is readable; it is healthy
  only while a dump newer than 25 hours exists
- `scripts/ops/backup.sh` does the same on demand
- Restore: `scripts/ops/restore.sh <dump> <db_with_restore_in_name>` rebuilds a scratch
  database and reports its table count
- Migrations: recorded in `schema_migrations`; each file runs once, in a transaction
- Bars: 5,000 most recent per symbol/timeframe, pruned every 30 minutes
- Gate evaluates the newest 5,000 closed trades, so verdict latency stays bounded
- API requests are capped at 1 MB and the server enforces 5s header / 30s write timeouts
- Logs: json-file, 10 MB × 3 per service
- Drawdown ladder: 3% daily deny, 8% weekly halt, 12% review, 20% peak kill
- Weekly halt clears on a new week; a manual halt is only cleared by a human

## Production checks

```bash
scripts/ops/health.sh           # every container healthy, core metrics fresh, bars recent
scripts/ops/watchdog.sh         # cron-friendly: restart the services that are down
scripts/verify/security-check.sh   # secrets untracked, loopback only, images pinned
scripts/ops/restore.sh <dump> <scratch_db>                # verify a dump safely
scripts/test/loadtest.sh 50000                             # time SQL on a scratch DB
scripts/test/loadtest-api.sh 200000                        # time API endpoints against a scratch DB
scripts/test/loadtest-orders.sh 200                         # stress the order path with the fake broker
scripts/ops/daily-summary.sh                               # one-line status, also sent via the webhook
scripts/verify/agent-smoke.sh                                 # agent loads the skill and calls quant_backtest
CONFIRM_RESTORE=yes scripts/ops/restore-live.sh <dump>    # destructive emergency restore
```

CI runs shellcheck, `go vet`/`go test`, both Python test suites and
`docker compose config` on every push (`.github/workflows/ci.yml`). The backup
service dumps the database daily; keep `watchdog.sh` on a five-minute cron so an
unhealthy container is restarted without a human.

## Readiness

See [`docs/production-readiness.md`](docs/production-readiness.md) for the
evidence-backed checklist and the remaining gaps.

## Runbook

Incident procedures live in [`docs/runbook.md`](docs/runbook.md): stale feed,
MT5 autotrading, halts, activation conflicts, RSI pauses, Hermes sidecar,
backups and emergency restore.

## Security

- Port 8001 has no authentication and allows arbitrary Python in the container.
  Keep it on loopback or a private network.
- Core publishes no port; the dashboard plugin proxies to it.
- `.env`, `SCRATCHPAD.md`, `data/` and `backups/` are gitignored.
- `/config` holds the Wine prefix, broker session and MQL5 code; treat it as secret.

## License

MIT for this repository. KasmVNC base image components carry their own licenses.