# Runbook

Operational procedures for hermes-quant. Every command runs from the repository
root with the stack up.

## First response

```bash
scripts/ops/health.sh                 # one line if healthy, a reason if not
docker compose --profile hermes ps    # container states
docker compose logs --tail 100 core
curl -s localhost:9119/api/health 2>/dev/null || true
```

`scripts/ops/watchdog.sh` is safe to run from cron every five minutes: it restarts
unhealthy or stopped services except MT5, with a per-service cooldown. It alerts
only when the stable failure code changes and sends one recovery message when
the stack is healthy again.

## Trading symptoms

### Orders rejected with retcode 10027
Algo Trading is off in the terminal. Open the desktop at
<http://127.0.0.1:3000> (loopback-only VNC with password auth from `PASSWORD`; tunnel over SSH),
click **Algo Trading** in the toolbar, then retry. This state does not survive a
terminal restart; check it after every MT5 restart.

### No new trades, bars are stale
```bash
docker compose exec -T core curl -sS localhost:8080/api/metrics | jq .last_bar_at
docker compose logs --tail 50 bridge
docker compose logs --tail 50 mt5
```
If the bridge answers but bars stop, restart the bridge
(`docker compose restart bridge`); if the terminal is down, restart `mt5` and
log in again. The brain runner skips stale bars, it does not trade on them.

### Account halted
```bash
docker compose exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -c "SELECT reason, source, created_at FROM halts WHERE cleared_at IS NULL ORDER BY id DESC"'
```
News halts clear themselves when the event window ends. A manual halt is only
cleared by a human in the dashboard or an admin `POST /api/resume` with an empty source and `X-Admin-Token: $CORE_ADMIN_TOKEN`.
Weekly halts clear on a new week; the kill switch never clears automatically.

### Activation returns 409 open positions
The account must be flat. Click **Flatten account** in the dashboard, then
activate. The gateway refuses activation while a position is open on purpose.

### RSI stops creating workspaces
```bash
docker compose ps qdrant
docker compose exec -T core curl -sS http://qdrant:6333/collections
docker compose logs --tail 50 brain | grep rsi
```
If Qdrant is down the cycle records `rag_error` and still evaluates the grid; if
no candidate beats the live sandbox, no workspace is created. That is a normal
outcome, not a failure.

## Scheduling

Host jobs are documented in [`ops/README.md`](../ops/README.md): host
prerequisites, `bootstrap-host.sh`, cron entries for the watchdog, the daily
summary and the weekly security check, plus systemd timers that load `.env`
through `EnvironmentFile`. `watchdog.sh` takes its own `flock`, so overlapping
runs are harmless.

## Daily status

```bash
scripts/ops/daily-summary.sh
```

Prints one line (equity, day PnL, halt, open positions, 24h trades, gate, RSI
cycles, backup age in hours) and sends the same line to `ALERT_WEBHOOK_URL` when
it is set in the environment or `.env`. A `backup_age_h=-1` means no dump was
found. A daily cron entry is enough; without a webhook `alert.sh` logs a warning
instead of failing silently.

The `backup` container is healthy only while a dump newer than 25 hours exists
and the last dump attempt did not fail, so the normal health probe also catches
a broken backup job. The backup loop retries failed dumps with bounded backoff
instead of sleeping 24 hours.

## Hermes

### Chat says gateway sidecar disconnected
Run exactly one Hermes container on the `/opt/data` volume; the dashboard is
supervised next to the gateway. Check `docker compose --profile hermes ps hermes` and restart it
with `docker compose --profile hermes restart hermes`. A second container on the
same home reproduces the loop.

### Dashboard login fails
```bash
grep '^CUSTOM_USER=' .env
grep '^PASSWORD=' .env
```
Use those exact values at <http://127.0.0.1:9119>. After changing them:
`docker compose --profile hermes up -d hermes` and hard-refresh the page.

### Plugins are not listed
After Hermes has created `data/hermes/config.yaml`, run
`bash scripts/ops/ensure-hermes-plugins.sh` (or rerun
`scripts/ops/bootstrap-host.sh`) to enable `quant` and `mt5-tools` and the
Webapp listener.

## Recover a workspace configuration from a backup

If a workspace was deleted or a destructive run removed it, the configuration is
still in the dumps.

```bash
bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz recover_restore
docker compose exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d recover_restore -c \
   "SELECT w.id, w.name, w.status, c.instrument, c.broker_symbol, c.timeframe,
           c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr,
           c.daily_dd_pct, c.strategy_family, c.params
    FROM workspaces w JOIN workspace_configs c ON c.workspace_id = w.id
    ORDER BY w.id"'
docker compose exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE recover_restore"'
```

Recreate the workspace from the dashboard (or `POST /api/workspaces`) with those
values. Activation stays manual and requires a flat account. Configs are
immutable, so this is a clone, not an edit.

## Data

### Never run e2e against live data

`scripts/test/e2e.sh` truncates every table and refuses to start without
`E2E_CONFIRM=yes`; it also refuses to run while the account has open positions
or is halted. Prefer `scripts/test/e2e-isolated.sh`: it requires
`E2E_CONFIRM=yes` and `E2E_MAINTENANCE=yes`, checks the live account is flat and
not halted, stops the live writers, creates a scratch database plus a temporary
core, copies the recorded bars, runs the suite, and restarts writers and removes
everything afterwards even on failure signals. The operator database is never
opened. The shared demo broker account still sees the test trades; use a
separate demo broker account for maintenance runs where possible.
`scripts/test/e2e-safe.sh` remains as a snapshot/restore alternative.

### Verify a backup
```bash
bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz verify_restore
```
This builds a scratch database, restores with `ON_ERROR_STOP` and a single
transaction, and verifies `schema_migrations` plus the required core tables; it
never touches the live database.

### Emergency restore of the live database
```bash
CONFIRM_RESTORE=yes bash scripts/ops/restore-live.sh backups/hermes-quant-<stamp>.sql.gz
bash scripts/ops/health.sh
```
The script validates the dump in a staging database first, snapshots the current
database to `backups/pre-restore-<stamp>.sql.gz`, stops writers, swaps databases
atomically, and restarts writers on every exit path. It is destructive; the
pre-restore snapshot is the rollback point if the current data still matters.

### Disk pressure
```bash
du -sh backups config data
docker system df
```
Backups keep seven files; compose logs rotate at 10 MB x 3. The MT5 Wine prefix
under `config/` grows slowly; never delete it while the terminal runs.

## Upgrades and migrations

Core applies SQL migrations on startup. Take a manual backup before pulling new
images or changing compose, and keep the previous image tag for rollback:

```bash
bash scripts/ops/backup.sh
docker compose --profile hermes pull
docker compose --profile hermes up -d
```

If a migration fails, core stays unhealthy. Roll back to the previous image tag
and restore the pre-upgrade dump with `scripts/ops/restore-live.sh` (it snapshots
the current database before swapping). Do not edit `schema_migrations` by hand.

## Limits of this runbook

- Outbound alerting requires `ALERT_WEBHOOK_URL` in `.env` (or the systemd
  environment). Without it, alerts are logged as skipped warnings.
- The MT5 VNC desktop is loopback-only and protected by the VNC password from `PASSWORD`;
  tunnel over SSH or disable it with `MT5_ENABLE_VNC=0`.
- MT5 restarts require a human to confirm the broker session and Algo Trading.
- Real-money incidents (wrong account, margin) are outside automation; halt the
  account first, investigate second.