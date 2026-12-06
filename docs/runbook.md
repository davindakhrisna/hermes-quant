# Runbook

Operational procedures for hermes-quant. Every command runs from the repository
root with the stack up.

## First response

```bash
scripts/ops/health.sh                 # one line if healthy, a reason if not
docker compose ps                 # container states
docker compose logs --tail 100 core
curl -s localhost:9119/api/health 2>/dev/null || true
```

`scripts/ops/watchdog.sh` is safe to run from cron every five minutes: it restarts
unhealthy services except MT5. It alerts only when the failure reason changes
and sends one recovery message when the stack is healthy again.

## Trading symptoms

### Orders rejected with retcode 10027
Algo Trading is off in the terminal. Open the desktop at
<http://127.0.0.1:3000>, click **Algo Trading** in the toolbar, then retry. This
state does not survive a terminal restart; check it after every MT5 restart.

### No new trades, bars are stale
```bash
docker compose exec -T core curl -sS localhost:8080/api/metrics | jq .last_bar_at
docker compose logs --tail 50 bridge
docker compose logs --tail 50 mt5
```
If the bridge answers but bars stop, restart the bridge
(`docker compose restart bridge`); if the terminal is down, restart `mt5` and
log in again. The runner skips stale bars, it does not trade on them.

### Account halted
```bash
docker compose exec -T postgres psql -U cloudquant -d cloudquant \
  -c "SELECT reason, source, created_at FROM halts WHERE cleared_at IS NULL ORDER BY id DESC"
```
News halts clear themselves when the event window ends. A manual halt is only
cleared by a human in the dashboard or `POST /api/resume` with an empty source.
Weekly halts clear on a new week; the kill switch never clears automatically.

### Activation returns 409 open positions
The account must be flat. Click **Flatten account** in the dashboard, then
activate. The gateway refuses activation while a position is open on purpose.

### RSI stops creating workspaces
```bash
docker compose ps qdrant
docker compose exec -T core curl -sS http://qdrant:6333/collections
docker compose logs --tail 50 runner | grep rsi
```
If Qdrant is down the cycle records `rag_error` and still evaluates the grid; if
no candidate beats the live sandbox, no workspace is created. That is a normal
outcome, not a failure.

## Scheduling

Host jobs are documented in [`ops/README.md`](../ops/README.md): cron entries for
the watchdog, the daily summary and the weekly security check, plus systemd
timers if you prefer them. `watchdog.sh` takes its own `flock`, so overlapping
runs are harmless.

## Daily status

```bash
scripts/ops/daily-summary.sh
```

Prints one line (equity, day PnL, halt, open positions, 24h trades, gate, RSI
cycles, backup age in hours) and sends the same line to `ALERT_WEBHOOK_URL` when
it is set. A `backup_age_h=-1` means no dump was found. A daily
cron entry is enough; without a webhook it only prints.

The `backup` container is healthy only while a dump newer than 25 hours exists,
so the normal health probe also catches a broken backup job.

## Hermes

### Chat says gateway sidecar disconnected
Run exactly one Hermes container on the `/opt/data` volume; the dashboard is
supervised next to the gateway. Check `docker compose ps hermes` and restart it
with `docker compose --profile hermes restart hermes`. A second container on the
same home reproduces the loop.

### Dashboard login fails
```bash
grep '^CUSTOM_USER=' .env
grep '^PASSWORD=' .env
```
Use those exact values at <http://127.0.0.1:9119>. After changing them:
`docker compose --profile hermes up -d hermes` and hard-refresh the page.

## Recover a workspace configuration from a backup

If a workspace was deleted or a destructive run removed it, the configuration is
still in the dumps.

```bash
bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz recover_restore
docker compose exec -T postgres psql -U cloudquant -d recover_restore -c \
  "SELECT w.id, w.name, w.status, c.instrument, c.broker_symbol, c.timeframe,
          c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr,
          c.daily_dd_pct, c.strategy_family, c.params
   FROM workspaces w JOIN workspace_configs c ON c.workspace_id = w.id
   ORDER BY w.id"
docker compose exec -T postgres psql -U cloudquant -d postgres -c "DROP DATABASE recover_restore"
```

Recreate the workspace from the dashboard (or `POST /api/workspaces`) with those
values. Activation stays manual and requires a flat account. Configs are
immutable, so this is a clone, not an edit.

## Data

### Never run e2e against live data

`scripts/test/e2e.sh` truncates every table and refuses to start without
`E2E_CONFIRM=yes`. Prefer `scripts/test/e2e-isolated.sh`: it stops the live writers,
creates a scratch database plus a temporary core, copies the recorded bars, runs
the suite, and removes everything afterwards. The operator database is never
opened. The shared demo broker account still sees the test trades.
`scripts/test/e2e-safe.sh` remains as a snapshot/restore alternative.

### Verify a backup
```bash
bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz verify_restore
```
This builds a scratch database and prints its table count; it never touches the
live database.

### Emergency restore of the live database
```bash
CONFIRM_RESTORE=yes bash scripts/ops/restore-live.sh backups/hermes-quant-<stamp>.sql.gz
bash scripts/ops/health.sh
```
The script stops writers, replaces the database and restarts them. It is
destructive; take a fresh backup first if the current data still matters.

### Disk pressure
```bash
du -sh backups config data
docker system df
```
Backups keep seven files; compose logs rotate at 10 MB x 3. The MT5 Wine prefix
under `config/` grows slowly; never delete it while the terminal runs.

## Limits of this runbook

- No outbound alerting is configured. Wire `scripts/ops/health.sh` into your own
  notification channel if you need pages.
- MT5 restarts require a human to confirm the broker session and Algo Trading.
- Real-money incidents (wrong account, margin) are outside automation; halt the
  account first, investigate second.