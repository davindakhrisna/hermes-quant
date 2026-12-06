# Handoff checkpoint — hermes-quant

Updated: 2026-12-06 (UTC). Written because the operator paused the session
("cukup"). Treat the live stack and git history as authoritative, not this file.

## Current live state

- Workspace: `SCALP BTCUSDm M1 v2`, id 1, status live, scalp-momentum, M1,
  params fast=3 slow=8, `daily_dd_pct=20`.
- `/api/state`: halted=false, equity ~474.57, day_pnl ~-2.94, open_positions=0,
  trades=5, gate_target=200.
- All 10 services healthy; core, brain, bridge, runner, news, backup run
  non-root with `no-new-privileges`.
- Only one workspace exists. Earlier workspaces were destroyed by destructive
  e2e runs before the guard existed; old configs may be recoverable from
  `backups/` (see runbook).

## Deploy state (important)

- Last commit: `9a75918` (docs: production hardening decisions). CI green.
- Commit `a77b652` (reject unknown strategy families) is **committed but not
  deployed**. The running core image predates it. Rebuild core and rerun e2e
  before claiming that validation is live.
- Everything before `a77b652` is deployed and verified.

## What is verified

- `E2E_CONFIRM=yes scripts/e2e-isolated.sh`: full suite on a scratch DB and a
  temporary core. Covers real MT5 order, sizing, stop rejection, idempotency,
  gate refuse/pass, postmortems, proposal lifecycle, workspace delete guards,
  DD ceiling rejection, runtime per-workspace DD rejection, close, monitor exit,
  one-live invariant, reconciliation, RSI promotion, backup and restore.
- Live operator DB untouched by the isolated suite; scratch DBs dropped.
- Agent: `scripts/agent-smoke.sh` returns `skill=yes oos_n=18` via Hermes itself.
- Security: `scripts/security-check.sh` checks loopback ports, untracked
  secrets, pinned images, non-root users and no-new-privileges.
- Load (post-hardening): gate 65 ms avg at 100k trades; 200 orders at 45/s with
  the fake broker, burst 20/20, 13 connections.
- Restore: scratch restore (14 tables) and destructive live restore both tested.
- Backups: daily service publishes a dump only after `gzip -t`; health requires
  a dump newer than 25 h.
- Soak: 60-minute run stopped early at operator request after 4 samples, all ok
  (`backups/soak-20261206T025742Z.log`). A 5-minute soak previously completed
  10 samples with 0 failures.
- CI: shellcheck, `go vet`/`go test`, brain tests, tool tests, compose config.

## Known traps

- `scripts/e2e.sh` truncates every table; it needs `E2E_CONFIRM=yes`. Prefer
  `scripts/e2e-isolated.sh`. `scripts/e2e-safe.sh` snapshots/restores.
- Do not restart containers during a soak; the health samples will record
  failures (this happened once).
- Dashboard changes need a hard refresh (Ctrl+Shift+R).
- Hermes prints a passive pnpm "install out of sync" warning; the agent works.
  Rebuilding the Hermes artifact is a maintenance task, not a functional bug.
- `strategy-improver` is a Hermes skill mounted at
  `/opt/data/skills/strategy-improver`, not a DSH skill.
- Compose healthcheck edits need `--force-recreate`; plain `up -d` may keep the
  old container.
- `daily_dd_pct` is immutable after creation; change means clone.

## Next agent: do this in order

1. `docker compose up -d --build core` and wait for healthy. This deploys
   family validation (`a77b652`).
2. `E2E_CONFIRM=yes scripts/e2e-isolated.sh`; confirm the new assertions
   "unknown strategy family is rejected" and "per-workspace daily DD rejects the
   order" pass, and the operator DB is untouched.
3. `bash scripts/agent-smoke.sh`, `bash scripts/security-check.sh`,
   `bash scripts/parse` no — just `bash scripts/health.sh`.
4. Start a clean soak and do not touch containers:
   `SOAK_INTERVAL=300 scripts/soak.sh 60` (or 1440 for the real 24h test).
5. Ask the operator for `ALERT_WEBHOOK_URL` and set it in `.env`; then
   `scripts/watchdog.sh` and `scripts/daily-summary.sh` can alert externally.
6. Ask the operator to hard-refresh the dashboard and confirm the Daily DD field
   and workspace list. No browser is installed on this host.
7. Optional: rebuild the Hermes artifact during a maintenance window to clear the
   pnpm warning. Stop runner first, disable live, then rebuild.

## Commands

```bash
docker compose ps
bash scripts/health.sh
bash scripts/daily-summary.sh
bash scripts/security-check.sh
E2E_CONFIRM=yes scripts/e2e-isolated.sh
bash scripts/loadtest-api.sh 100000
bash scripts/loadtest-orders.sh 200
bash scripts/agent-smoke.sh
bash scripts/soak.sh 60
cd src/core && go test ./...
cd src/brain && python -m unittest discover -s tests -t .
```

## References

- `docs/runbook.md` — incidents, restore, recovery of workspace configs.
- `docs/production-readiness.md` — evidence checklist and known gaps.
- `.agents/notes/implemented/process/2026-12-06-production-hardening.md` — why
  the hardening decisions exist.
