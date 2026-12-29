# Scheduling

Docker restart policies supervise the stack; these host jobs add freshness, backup, summary and security-drift checks. Replace `/opt/hermes-quant` with the checkout path and `REPLACE_ME` with the repo-owning `docker` user.

## Host prerequisites

- Docker Engine + Compose v2.24, `linux/amd64`, 4 CPU, 16 GiB RAM, 20 GiB free disk (compose budget 11 GiB RAM / 13 GiB swap).
- Host tools: `bash`, `jq`, `curl`, `flock`, `find`, `date`, `timeout`, `python3`, `shellcheck` (local lint).
- Operator user must own the checkout and be in the `docker` group.
- Run `bash scripts/ops/bootstrap-host.sh` once after setting real `.env` secrets. It creates `backups/`, `config/` and `data/hermes/` with `UID`/`GID`, enforces `.env` mode 600, validates compose and enables Hermes plugins if `data/hermes/config.yaml` exists.

## cron

`bootstrap-host.sh` creates `backups/`; cron redirection fails without it.

```cron
*/5 * * * * cd /opt/hermes-quant && scripts/ops/watchdog.sh >> backups/watchdog.cron.log 2>&1
0 1 * * *   cd /opt/hermes-quant && scripts/ops/daily-summary.sh >> backups/summary.cron.log 2>&1
0 4 * * 0   cd /opt/hermes-quant && scripts/verify/security-check.sh >> backups/security.cron.log 2>&1
```

`watchdog.sh` takes its own `flock` (overlaps harmless), restarts unhealthy/stopped `core`, `brain`, `bridge`, `qdrant`, `postgres`, `backup` and `hermes` with per-service cooldown, and never restarts `mt5` (broker session needs a human). Rotate cron logs with logrotate or periodic `truncate -s 0`.

## systemd

```bash
sudo cp ops/hermes-quant-watchdog.service /etc/systemd/system/
sudo cp ops/hermes-quant-watchdog.timer /etc/systemd/system/
sudo cp ops/hermes-quant-summary.service /etc/systemd/system/
sudo cp ops/hermes-quant-summary.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-quant-watchdog.timer hermes-quant-summary.timer
```

Units load `/opt/hermes-quant/.env` via `EnvironmentFile` (including `ALERT_WEBHOOK_URL`); update path and `User=` if the checkout differs.

```bash
systemctl list-timers 'hermes-quant-*'
journalctl -u hermes-quant-watchdog.service -n 20
```

## Notes

- Jobs are read-only unless a container is unhealthy/stopped; only then does the watchdog restart it. MT5 is never auto-restarted.
- Alerts leave only through `ALERT_WEBHOOK_URL`; unset logs a warning instead of failing silently (systemd loads it from `.env`).
- Pin `HERMES_IMAGE` to a release tag or digest; security-check rejects `:latest`.
- MT5 VNC is loopback-only with the password from `PASSWORD`: tunnel over SSH or set `MT5_ENABLE_VNC=0` on headless hosts.
- Plugin bootstrap: after Hermes creates `data/hermes/config.yaml`, run `bash scripts/ops/ensure-hermes-plugins.sh` (or rerun `bootstrap-host.sh`) to enable `quant`, `mt5-tools` and the Webapp listener.
- Backups write to `backups/` as `UID`/`GID`, keep 7 files and fail loudly if unwritable; the backup container is unhealthy on a failed attempt or dump older than 25h. Verify with `scripts/ops/restore.sh`; emergency restore uses `restore-live.sh` (staging validation, snapshot, atomic swap, writers restarted).
