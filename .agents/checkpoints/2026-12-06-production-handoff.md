# Handoff checkpoint — production hardening

Date: 2026-12-06 (UTC). Stack runs locally on this host, loopback only.

## Live state at checkpoint

- One live workspace: `SCALP BTCUSDm M1 v2` (scalp-momentum, M1, params fast=3 slow=8).
- Account/equity is read from the broker every sync; treat `/api/state` as truth.
- Daily drawdown ceiling is 20% (account guardrail); each workspace can set a
  lower `daily_dd_pct` at creation. Effective limit = min(workspace, account).
- RSI auto-promotes a draft workspace when the live win rate is below target
  with >= 30 samples and the sandbox comparison passes. No human approval.

## Architecture

- `hermes` (gateway + dashboard in one container, profile `hermes`) talks to
  `core` over the internal network; core is not published.
- `core` (Go) owns orders, risk, ledger and the HTTP API.
- `brain`/runner (Python) speaks only to core, never to the MT5 bridge.
- `bridge` is the only RPyC/MT5 client. `mt5` is real MT5 under Wine.
- `qdrant` stores RAG vectors for RSI; hashed embeddings, no API key.
- Data: Postgres 17. Backups in `backups/`, daily service keeps 7.

## What is verified

- `scripts/e2e.sh` (full trade loop, RSI promotion, delete, backup, restore).
- Unit tests: Go, brain, tools plugin. Shellcheck clean.
- Load tests: 200k trades, gate ~124 ms; 300 orders at ~42 orders/s fake broker.
- Health: all 10 services healthy; backup healthy only with a dump < 25 h.
- Security: loopback only, secrets untracked, images tagged/digested.
- Restore live tested on the real DB (14 tables, workspace survived).
- Soak: 10 samples, 0 failures; a 60-minute soak is restarted after e2e runs.
- Agent: Hermes one-shot used the strategy-improver skill and quant_backtest
  (returned out-of-sample n=18, expectancy -0.519R) without trading.

## Known traps

- `scripts/e2e.sh` and `scripts/restore-live.sh` are destructive: e2e truncates
  all tables. Do not run e2e against a database holding workspaces you care about.
  This is why earlier workspaces disappeared.
- Dashboard changes need a hard refresh (Ctrl+Shift+R); bundle is served from the
  plugin mount.
- Hermes skill `strategy-improver` lives in `src/skills/strategy-improver` and is
  mounted at `/opt/data/skills/strategy-improver`. It is a Hermes skill, not a DSH
  skill; dsh-trading is not part of this repository.
- `daily_dd_pct` is immutable after creation like the rest of the config.
- After editing compose healthchecks, use `--force-recreate` for the affected
  service; plain `up -d` may keep the old container.

## Handy commands

```bash
docker compose ps
bash scripts/health.sh
bash scripts/daily-summary.sh
bash scripts/watchdog.sh
bash scripts/soak.sh 60
bash scripts/loadtest-api.sh 200000
bash scripts/loadtest-orders.sh 300
bash scripts/verify.sh
cd src/core && go test ./...
cd src/brain && python -m unittest discover -s tests -t .
```

## Open items

- CI is green (shellcheck, go vet/test, Python, compose config).
- Family validation is committed but not yet deployed; rebuild core after the
  current soak and rerun the isolated e2e.
- 24-hour soak still needs wall-clock time.
- Outbound alerts need `ALERT_WEBHOOK_URL` from the operator.
- E2E should eventually run against an isolated database instead of truncating
  the operator's.
- Dashboard daily-DD field needs a visual check after refresh.
- `e2e.sh` requires `E2E_CONFIRM=yes`. `e2e-isolated.sh` runs the full suite on a
  scratch database with a temporary core (verified: live workspace and history
  untouched, scratch DB dropped). `e2e-safe.sh` remains as snapshot/restore.