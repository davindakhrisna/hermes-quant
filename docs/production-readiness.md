# Production readiness

Status per 2026-12-06. Every line points at a command or an artifact that can be
re-run; nothing here is a claim without a probe.

## Security

- [x] Only loopback ports are published — `scripts/verify/security-check.sh`
- [x] Secrets are not tracked, `.env` is mode 600 — same script
- [x] Images are tagged or pinned by digest (Qdrant by digest, Postgres by tag)
- [x] Core, brain and bridge run as uid 10001, not root (Dockerfiles)
- [x] App containers run non-root with `no-new-privileges:true` — enforced by
      `scripts/verify/security-check.sh`
- [x] API body limit 1 MB, 5s header / 30s write / 60s idle timeouts
- [x] No agent tool can flip the live switch or resume a halt

## Reliability

- [x] Restart policies on every service; log rotation 10 MB x 3
- [x] Healthchecks on all services; core health is a database ping (`/readyz`)
- [x] Backup service writes a dump only after `gzip -t`, keeps 7, freshness
      check < 25h in its own healthcheck
- [x] `scripts/ops/restore.sh` restores into a scratch database (14 tables)
- [x] `CONFIRM_RESTORE=yes scripts/ops/restore-live.sh` tested on the real database
- [x] `scripts/test/e2e-isolated.sh` runs the full suite on a scratch database and a
      temporary core; operator data untouched
- [x] CI: shellcheck, `go vet`/`go test`, both Python suites, compose config

## Observability

- [x] `/api/metrics`: equity, day PnL, trades 24h, gate, bar age, db connections
- [x] `scripts/ops/health.sh`: every container, metrics freshness, bar age, connections
- [x] `scripts/ops/watchdog.sh` (flock, cron-safe): restarts unhealthy services
- [x] `scripts/ops/daily-summary.sh`: one line, optionally POSTed to a webhook
- [x] `scripts/ops/alert.sh`: outbound JSON only when `ALERT_WEBHOOK_URL` is set
- [x] Load: gate 65ms avg at 100k trades; 200 orders at 45 orders/s with a
      fake broker; both harnesses leave the operator database untouched
- [x] Soak harness `scripts/test/soak.sh`; load harnesses for SQL, API and orders
- [ ] 24-hour soak with wall-clock time (harness ready, not yet run)

## Trading layer

- [x] Exactly one live workspace; activation requires flat
- [x] Config immutable; clone to change; per-workspace daily DD capped by the 20%
      account ceiling and rejected above it at creation
- [x] Gate in R: 200 trades, expectancy, profit factor, drawdown, overlap
- [x] Breakers: daily, weekly, review, 20% peak kill
- [x] RSI: Qdrant memory, grid search, sandbox vs live config, automatic
      promotion without human approval
- [x] Agent: `quant_backtest` tool and `strategy-improver` skill verified through
      Hermes itself; `scripts/verify/agent-smoke.sh` re-runs that check

## E2E coverage

`scripts/test/e2e-isolated.sh` covers: halt ownership, weekly breaker, gate refuse and
pass, postmortems, proposal lifecycle, workspace delete guards, DD ceiling
rejection, runtime per-workspace DD rejection, real MT5 order with server-side sizing, stop-loss rejection,
idempotency and conflict, close via API, monitor exit, one-live invariant,
reconciliation, RSI promotion, backup and restore.

## Known gaps

- Outbound alerting needs an operator-provided `ALERT_WEBHOOK_URL`.
- The isolated e2e still uses the shared demo broker account; it cannot isolate
  the broker side.
- Hermes prints a pnpm "install out of sync" warning; the agent works, but the
  container artifact should be rebuilt during a maintenance window.
- Dashboard layout changes need visual confirmation after a hard refresh.
- 24-hour soak and a longer load profile are wall-clock items.