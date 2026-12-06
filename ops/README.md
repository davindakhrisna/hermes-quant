# Scheduling

The stack supervises itself with Docker restart policies. These host-level jobs
add the checks Docker cannot do: freshness, backups, summaries and security
drift.

Replace `/opt/hermes-quant` with the checkout path and `REPLACE_ME` with the
user that owns the repository and can run `docker`.

## cron

```cron
*/5 * * * * cd /opt/hermes-quant && scripts/ops/watchdog.sh >> backups/watchdog.cron.log 2>&1
0 1 * * *   cd /opt/hermes-quant && scripts/ops/daily-summary.sh >> backups/summary.cron.log 2>&1
0 4 * * 0   cd /opt/hermes-quant && scripts/verify/security-check.sh >> backups/security.cron.log 2>&1
```

`watchdog.sh` takes its own `flock`, so a slow run never overlaps the next one.

## systemd

```bash
sudo cp ops/hermes-quant-watchdog.service /etc/systemd/system/
sudo cp ops/hermes-quant-watchdog.timer /etc/systemd/system/
sudo cp ops/hermes-quant-summary.service /etc/systemd/system/
sudo cp ops/hermes-quant-summary.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-quant-watchdog.timer hermes-quant-summary.timer
```

Check:

```bash
systemctl list-timers 'hermes-quant-*'
journalctl -u hermes-quant-watchdog.service -n 20
```

## Notes

- Both jobs are read-only unless a container is unhealthy; only then does the
  watchdog restart it.
- MT5 is never restarted by the watchdog; its broker session needs a human.
- Alerts leave the machine only through `ALERT_WEBHOOK_URL`.
