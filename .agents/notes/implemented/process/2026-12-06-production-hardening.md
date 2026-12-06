# Production hardening decisions

Context: the stack had to move from "works on the demo account" to something an
operator can leave running. The decisions below are shipped behaviour; each one
is enforced in code or in a script, not in a prompt.

## Per-workspace daily drawdown

The account keeps a 20% ceiling. Each workspace stores `daily_dd_pct` and the
risk engine uses `min(workspace, ceiling)`. Values above the ceiling are
rejected at creation with 400, not silently clamped. A 6% day loss on a 5%
workspace rejects orders in the e2e suite.

The setting is part of the immutable config: changing it means cloning a
workspace.

## Isolated e2e

`scripts/e2e.sh` still truncates tables, but it now requires
`E2E_CONFIRM=yes`. `scripts/e2e-isolated.sh` creates a scratch database and a
temporary core, copies recorded bars for the RSI sandbox, runs the suite and
removes everything. `scripts/e2e-safe.sh` snapshots and restores the operator
database as a fallback. This exists because earlier runs destroyed operator
workspaces.

## Readiness and health

Core exposes `/readyz` that pings Postgres; the compose healthcheck uses it.
Brain and runner healthchecks call core, so the chain covers db -> core -> worker.
Backups are healthy only while a dump newer than 25 hours exists, and dumps are
published only after `gzip -t`.

## Runtime hardening

Application containers run as uid 10001 with `no-new-privileges:true`.
`scripts/security-check.sh` fails if a container becomes root or loses the flag,
if a published port is not loopback, or if a secret assignment appears in a
tracked file.

## Alerting

Watchdog alerts once per distinct failure reason and sends one recovery message.
It only posts when `ALERT_WEBHOOK_URL` is set, so no external service is
required. Daily summary includes backup age.

## Input validation

Workspace creation rejects unknown strategy families and daily drawdown above
the ceiling. The dashboard form exposes the DD field; the value is shown in the
workspace list.

## Verification

```bash
scripts/health.sh
scripts/security-check.sh
E2E_CONFIRM=yes scripts/e2e-isolated.sh
scripts/loadtest-api.sh 100000
scripts/loadtest-orders.sh 200
scripts/agent-smoke.sh
```

## Open

The family validation commit still needs a core rebuild and an e2e run after the
current soak finishes. A 24-hour soak and an operator-provided webhook remain
wall-clock/operator items. Hermes prints a passive pnpm warning; rebuilding its
container artifact is a maintenance task.
