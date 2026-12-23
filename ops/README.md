# Scheduling

The stack supervises itself with Docker restart policies. These host-level jobs
add the checks Docker cannot do: freshness, backups, summaries and security
drift.

Replace `/opt/hermes-quant` with the checkout path and `REPLACE_ME` with the
user that owns the repository and can run `docker`.

## Host prerequisites

- Docker Engine + Compose v2.24, `linux/amd64` host, 4 CPU, 16 GiB RAM, 20 GiB
  free disk (the compose memory budget is 11 GiB RAM / 13 GiB swap).
- Host tools: `bash`, `jq`, `curl`, `flock`, `find`, `date`, `timeout`,
  `python3`, `shellcheck` (for local lint).
- The operator user must be in the `docker` group (or run with equivalent
  access) and own the checkout.
- Run `bash scripts/ops/bootstrap-host.sh` once after copying `.env.example` to
  `.env` and setting real secrets. It creates `backups/`, `config/` and
  `data/hermes/` owned by the `UID`/`GID` from `.env`, enforces `.env` mode
  600, validates compose config, and enables the Hermes plugins when
  `data/hermes/config.yaml` already exists.

## cron

Create the log directory first; cron redirection fails if `backups/` is
missing. `bootstrap-host.sh` creates it.

```cron
*/5 * * * * cd /opt/hermes-quant && scripts/ops/watchdog.sh >> backups/watchdog.cron.log 2>&1
0 1 * * *   cd /opt/hermes-quant && scripts/ops/daily-summary.sh >> backups/summary.cron.log 2>&1
0 4 * * 0   cd /opt/hermes-quant && scripts/verify/security-check.sh >> backups/security.cron.log 2>&1
```

`watchdog.sh` takes its own `flock`, so a slow run never overlaps the next one.
It restarts unhealthy or stopped `core`, `brain`, `bridge`, `qdrant`,
`postgres`, `backup` and `hermes` containers with a per-service cooldown, and
never restarts `mt5` because its broker session needs a human. Rotate the cron
logs with logrotate or a periodic `truncate -s 0` if you keep them long-term.

## systemd

```bash
sudo cp ops/hermes-quant-watchdog.service /etc/systemd/system/
sudo cp ops/hermes-quant-watchdog.timer /etc/systemd/system/
sudo cp ops/hermes-quant-summary.service /etc/systemd/system/
sudo cp ops/hermes-quant-summary.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-quant-watchdog.timer hermes-quant-summary.timer
```

The units load `/opt/hermes-quant/.env` through `EnvironmentFile`, including
`ALERT_WEBHOOK_URL`. Update the path and `User=` if your checkout differs.

Check:

```bash
systemctl list-timers 'hermes-quant-*'
journalctl -u hermes-quant-watchdog.service -n 20
```

## Notes

- Both jobs are read-only unless a container is unhealthy or stopped; only then
  does the watchdog restart it.
- MT5 is never restarted by the watchdog; its broker session needs a human.
- Alerts leave the machine only through `ALERT_WEBHOOK_URL`. When it is unset,
  `alert.sh` logs a warning instead of failing silently; set it in `.env` (the
  systemd units load it automatically).
- Pin `HERMES_IMAGE` to a release tag or digest in `.env`; the security check
  rejects the default `:latest` image.
- The MT5 VNC desktop is loopback-only and protected by the VNC password from `PASSWORD`.
  Tunnel over SSH or set `MT5_ENABLE_VNC=0` on headless hosts.
- Hermes plugin bootstrap: after Hermes has created `data/hermes/config.yaml`,
  run `bash scripts/ops/ensure-hermes-plugins.sh` (or rerun
  `bootstrap-host.sh`) to enable the `quant` and `mt5-tools` plugins and the
  Webapp listener.
- Backups write to `backups/` as the `UID`/`GID` from `.env`; the backup
  service fails loudly if the directory is not writable. Verify restores with
  `scripts/ops/restore.sh`; emergency live restores use `restore-live.sh`,
  which validates in staging, snapshots the current database, and restarts
  writers on every exit path.
