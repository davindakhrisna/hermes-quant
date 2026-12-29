# Production readiness

Status per 2026-12-30. Every row points at a re-runnable probe.

## Security

| Status | Check | Probe |
|---|---|---|
| [x] | Only loopback ports published | `scripts/verify/security-check.sh` |
| [x] | RPyC 8001 unpublished; `core`→`bridge` on internal control; `mt5` on execution network | `scripts/verify/security-check.sh` |
| [x] | Secrets untracked, `.env` mode 600, placeholders rejected | `scripts/verify/security-check.sh` |
| [x] | Images tagged/pinned (Qdrant digest, Postgres tag); `HERMES_IMAGE` pinned | `scripts/verify/security-check.sh` |
| [x] | `core`, `brain`, `bridge` as uid 10001; app containers non-root + `no-new-privileges:true` | Dockerfiles, `scripts/verify/security-check.sh` |
| [x] | API body 1 MB; 5s header / 30s write / 60s idle timeouts | Core HTTP server |
| [x] | No agent tool can flip live or resume a halt | `scripts/verify/verify-plugin.sh` |
| [ ] | MT5/Wine runs as root; VNC loopback-only, password from `PASSWORD` | Tunnel over SSH or `MT5_ENABLE_VNC=0` |

## Reliability

| Status | Check | Probe |
|---|---|---|
| [x] | Restart policies, logs 10 MB × 3, stop grace periods | `compose.yaml` |
| [x] | Healthchecks on all services; core health = DB ping (`/readyz`) | `bash scripts/verify/verify.sh` |
| [x] | Backup writes after `gzip -t`, keeps 7, bounded retry; unhealthy on failed attempt or dump >25h | `scripts/ops/backup-healthcheck.sh` |
| [x] | `bootstrap-host.sh` prepares writable host dirs | `scripts/ops/bootstrap-host.sh` |
| [x] | `restore.sh`: scratch DB, `ON_ERROR_STOP`, single transaction, schema/table checks | `bash scripts/ops/restore.sh backups/hermes-quant-<stamp>.sql.gz verify_restore` |
| [x] | `restore-live.sh`: staging validate, snapshot, atomic swap, writers restarted on every exit | `CONFIRM_RESTORE=yes bash scripts/ops/restore-live.sh backups/hermes-quant-<stamp>.sql.gz` |
| [x] | `e2e-isolated.sh`: scratch DB + temporary core, operator data untouched, maintenance confirmation | `E2E_CONFIRM=yes E2E_MAINTENANCE=yes bash scripts/test/e2e-isolated.sh` |
| [x] | CI: shellcheck, `go vet`/`go test`, ruff, both Python suites, compose config, RAM budget; publish waits for CI | `.github/workflows/` |

## Observability

| Status | Check | Probe |
|---|---|---|
| [x] | `/api/metrics`: equity, day PnL, 24h trades, gate, bar age, DB connections | `bash scripts/ops/health.sh` |
| [x] | `health.sh`: expected containers (incl. stopped), live bars, session/weekend/holiday freshness, connections | `bash scripts/ops/health.sh` |
| [x] | `watchdog.sh`: `flock`, cron-safe, restart cooldown, stable alert key, bounded logs | `scripts/ops/watchdog.sh` |
| [x] | `daily-summary.sh`: one line, optional webhook | `scripts/ops/daily-summary.sh` |
| [x] | `alert.sh`: JSON POST with `curl --fail` when `ALERT_WEBHOOK_URL` set; warns when unset | `scripts/ops/alert.sh` |
| [x] | Load: gate 65ms avg at 100k trades; 200 orders at 45/s with fake broker; operator DB untouched | `scripts/test/loadtest.sh` |
| [x] | Soak + SQL/API/order load harnesses | `scripts/test/soak.sh`, `scripts/test/loadtest*.sh` |
| [ ] | 24-hour soak with wall-clock time (harness ready, not yet run) | — |

## Trading layer

| Status | Check | Probe |
|---|---|---|
| [x] | One live workspace; activation requires flat | `scripts/test/e2e-isolated.sh` |
| [x] | Config immutable (clone to change); per-workspace daily DD capped by 20% ceiling, rejected above | `scripts/test/e2e-isolated.sh` |
| [x] | Gate in R: 200 trades, expectancy, profit factor, drawdown, overlap | `scripts/test/e2e-isolated.sh` |
| [x] | Breakers: daily, weekly, review, 20% peak kill | `scripts/test/e2e-isolated.sh` |
| [x] | RSI: Qdrant memory, grid search, sandbox vs live, auto-promotion | `scripts/test/e2e-isolated.sh` |
| [x] | Agent: `quant_backtest` + `strategy-improver` verified through Hermes | `bash scripts/verify/agent-smoke.sh` |
| [x] | MT5 dry-run health check: `NORMAL` (RPyC, Algo Trading, `mt5.order_check`), `HERETIC` (RPyC, `gui-agent`/`win-gui`/X11, no orders) | **Check Health**; `src/core/internal/mt5instances/health_check_test.go`, `src/bridge/test_bridge.py` |
| [x] | Multi-MT5 lifecycle, portal selector, Overview All-Accounts selector | `src/core/internal/mt5instances/mt5instances_test.go`, `src/dashboard/dashboard/test_dashboard.py` |

## E2E coverage

`scripts/test/e2e-isolated.sh` covers halt ownership, weekly breaker, gate refuse/pass, postmortems, proposal lifecycle, delete guards, DD ceiling + runtime per-workspace DD rejection, real MT5 order + server-side sizing, SL rejection, idempotency/conflict, API close, monitor exit, one-live invariant, reconciliation, RSI promotion, backup/restore.

## Verification commands

```bash
bash scripts/verify/verify.sh
bash scripts/verify/security-check.sh
bash scripts/verify/verify-plugin.sh
bash scripts/verify/check-theme.sh
bash scripts/verify/agent-smoke.sh
bash scripts/ops/health.sh
cd src/core && go test ./... && go vet ./
cd src/brain && python -m unittest discover -s tests -t . && ruff check .
python -m unittest discover -s src/bridge -p "test_*.py"
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s src/dashboard/dashboard -p "test_*.py"
```

## Known gaps

- Outbound alerts need `ALERT_WEBHOOK_URL`; unset logs skipped warnings.
- Isolated e2e uses the shared demo broker; use a separate demo account for maintenance where possible.
- MT5/Wine runs as root; non-root needs an engine change. VNC is loopback-only, password from `PASSWORD`.
- Hermes prints a pnpm "install out of sync" warning; rebuild during maintenance.
- Dashboard layout changes need visual confirmation after hard refresh.
- 24-hour soak and longer load profile remain wall-clock items.
