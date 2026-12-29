# Runbook

Operational procedures for hermes-quant. Run from the repo root with the stack up.

## Incident playbook

| Symptom | Section |
|---|---|
| Containers, sidecar, feed or RSI down | First response, Hermes, RSI |
| Orders rejected, stale bars, halt, 409 | Trading incidents, MT5 health check |
| Backup, restore, upgrade, disk, e2e | Operations |
| Multiple accounts or desktops | Multi-MT5 |

## First response
```bash
scripts/ops/health.sh                 # one line if healthy, a reason if not
docker compose --profile hermes ps    # container states
docker compose logs --tail 100 core
curl -s localhost:9119/api/health 2>/dev/null || true
```

- `scripts/ops/watchdog.sh` (cron-safe `flock`, 5 min): restarts unhealthy/stopped `core`, `brain`, `bridge`, `qdrant`, `postgres`, `backup`, `hermes` with cooldown; dedupes alerts and sends one recovery message; never restarts MT5.
- `scripts/ops/daily-summary.sh`: one-line status (equity, day PnL, halt, gate, backup age) posted to `ALERT_WEBHOOK_URL` when set; `backup_age_h=-1` means no dump. Host setup: [`ops/README.md`](../ops/README.md).

## Trading incidents

### Algo Trading off (`retcode 10027`)
1. Open `http://127.0.0.1:3000` (loopback VNC, password from `PASSWORD`).
2. Click **Algo Trading** in the toolbar and retry; recheck after every MT5 restart (not persisted).

### Stale bars or no new trades
```bash
docker compose exec -T core curl -sS localhost:8080/api/metrics | jq .last_bar_at
docker compose logs --tail 50 bridge
docker compose logs --tail 50 mt5
```
1. Bridge answers but bars stop: `docker compose restart bridge`.
2. Terminal down: restart `mt5` and log in again. The runner skips stale bars.

### Halt and activation
```bash
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT reason, source, created_at FROM halts WHERE cleared_at IS NULL ORDER BY id DESC"'
```
1. News halts clear at window end; weekly halts on a new week; the kill switch never auto-clears.
2. Manual halt clears only in the dashboard or admin `POST /api/resume` with empty source and `X-Admin-Token: $CORE_ADMIN_TOKEN`.
3. Activation 409: **Flatten account**, then activate; the gateway refuses while any position is open.
4. Broker account change resets drawdown baselines, halts the account and locks live trading; a human reviews guardrails and re-arms in the dashboard.

### MT5 health check (dry-run)
1. **Accounts & Risk → Check Health**, or:
```bash
docker compose exec -T core sh -c 'curl -sS -X POST -H "X-Admin-Token: $CORE_ADMIN_TOKEN" http://127.0.0.1:8080/api/mt5/instances/primary/health-check'
```
2. `NORMAL`: container, RPyC, account, Algo Trading, symbol lookup, `mt5.order_check`; read-only, never places an order. Fix the named failure and re-run.
3. `HERETIC`: container, RPyC, account, symbol lookup, `gui-agent`/`win-gui` and X11 (`x11_automation`, `win_gui_ready`). LiveUpdate auto-dismisses without restart; blocking dialog, missing `DISPLAY`/`xdotool` or dead `win-gui` fails closed.
4. Restart via dashboard or `docker compose restart mt5` (primary), log in again and re-check.

### RSI stops creating workspaces
```bash
docker compose ps qdrant
docker compose exec -T core curl -sS http://qdrant:6333/collections
docker compose logs --tail 50 brain | grep rsi
```
Qdrant down records `rag_error` but the grid still evaluates; no candidate beating the live sandbox means no workspace, which is normal.

## Hermes
### Chat says gateway sidecar disconnected
1. Run one Hermes container per `/opt/data`; check `docker compose --profile hermes ps hermes`.
2. `docker compose --profile hermes restart hermes`; a second container on the same home reproduces the loop.

### Dashboard login fails
```bash
grep '^CUSTOM_USER=' .env
grep '^PASSWORD=' .env
```
Use exact values at `http://127.0.0.1:9119`; after changes: `docker compose --profile hermes up -d hermes` then hard-refresh.

### Plugins not listed
After Hermes creates `data/hermes/config.yaml`, run `bash scripts/ops/ensure-hermes-plugins.sh` (or `scripts/ops/bootstrap-host.sh`) to enable `quant`, `mt5-tools`, Webapp listener.

## Multi-MT5
1. **Accounts & Risk → Add MT5 instance** (slug 2–24 lowercase/digits/hyphens, mode, optional max risk) or `POST /api/mt5/instances`; `MAX_MT5_INSTANCES=5` default; `primary` cannot be deleted.
2. Log in per account at `http://127.0.0.1:3000/?instance=<slug>` (portal selector).
3. **Overview**: **Overall (All Accounts)** or one MT5; **Check Health**, **Restart**, **Delete** in Accounts & Risk (delete refuses open positions unless forced).

## Operations
### Verify and restore
1. Verify in scratch DB (live untouched):
```bash
bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz verify_restore
```
2. Emergency live restore (staging validate, snapshot, atomic swap, writers restarted):
```bash
CONFIRM_RESTORE=yes bash scripts/ops/restore-live.sh backups/hermes-quant-<stamp>.sql.gz
bash scripts/ops/health.sh
```

### Recover a deleted workspace config
```bash
bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz recover_restore
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d recover_restore -c "SELECT w.id, w.name, w.status, c.instrument, c.broker_symbol, c.timeframe, c.session_start_utc, c.session_end_utc, c.target_wr, c.target_rr, c.daily_dd_pct, c.strategy_family, c.params FROM workspaces w JOIN workspace_configs c ON c.workspace_id = w.id ORDER BY w.id"'
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE recover_restore"'
```
Recreate via dashboard or `POST /api/workspaces`; configs are immutable (clone), activation manual and flat-only.

### Upgrades and disk
```bash
bash scripts/ops/backup.sh
docker compose --profile hermes pull
docker compose --profile hermes up -d
```
1. Core applies migrations on startup. Failed migration: roll back to previous image tag and restore pre-upgrade dump with `scripts/ops/restore-live.sh`; never edit `schema_migrations`.
2. Disk: `du -sh backups config data`, `docker system df`. Backups keep 7; logs rotate 10 MB × 3; never delete the MT5 Wine prefix under `config/` while running.
3. Never run `scripts/test/e2e.sh` on live data (truncates all tables, needs `E2E_CONFIRM=yes`, refuses open positions/halt). Prefer `scripts/test/e2e-isolated.sh` (`E2E_CONFIRM=yes`, `E2E_MAINTENANCE=yes`, scratch DB, stops writers); shared demo broker sees test trades, prefer a separate demo account; `scripts/test/e2e-safe.sh` remains a snapshot/restore alternative.

## Limits
Alerts need `ALERT_WEBHOOK_URL` in `.env` or systemd (unset logs warnings); VNC is loopback-only (tunnel or `MT5_ENABLE_VNC=0`); a human must confirm broker session and Algo Trading after MT5 restarts; real-money incident: halt first, investigate second.
