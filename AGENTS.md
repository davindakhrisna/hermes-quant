# AGENTS.md

Project: **hermes-quant** — one Docker Compose stack that runs a 24/7 autonomous
NASDAQ index CFD trading system: MT5 under Wine as the execution engine, a Go
control plane, a Python research/strategy plane, and Hermes as the agent
front-end with BYOK credentials.

## Hard invariants

These are enforced in code, not by convention. Breaking one is a bug, not a
trade-off.

1. **Exactly one live workspace.** Postgres partial unique index, gateway check
   per order, promotion only when flat. Never allow a second order-sending
   workspace.
2. **Workspace config is immutable, except the UTC trading session window.**
   The human may edit `session_start_utc` / `session_end_utc` in place from the
   dashboard; every other config change means clone into a new workspace.
   The RSI loop may create promoted drafts automatically; a human only chooses
   which workspace is live.
3. **Guardrails are not agent-writable.** Daily/weekly/kill drawdown,
   risk-per-trade and the live-trading switch live in the account plane,
   written only by the dashboard. The human owns workspace add, delete and
   manual activation; the agent reads everything and only creates promoted
   drafts. A deterministic core worker may auto-activate a draft ONLY after
   its shadow forward test passes the code gate; no agent tool or Hermes
   prompt can activate a workspace.
4. **No hardcoded instrument facts.** Symbol, contract size, tick value, tick
   size, swap, volume limits all come from `symbol_info()` /
   `account_info()` at runtime. Cent accounts (`USTEC.c`) must work without
   code changes.
5. **Time in UTC.** Sessions, bars, orders and fills store UTC; broker time is
   recorded alongside as a stamp, never used as the source of a schedule.
   Trading-day boundary = session start, not midnight.
6. **Samples are measured in R.** Percent equity is display only, so position
   sizing changes never invalidate a sample.
7. **One compose.** Every runtime service ships in `compose.yaml`. No
   sidecar installed by hand on the VPS, no second compose file.
8. **Prompts are not enforcement.** If a rule matters, it exists as a code
   check in `src/core` or `src/brain`. A rule that lives only in a prompt pack is a
   suggestion.
9. **The dashboard is a Hermes plugin, never a fork.** Hermes exposes
   `manifest.json` plus a drop-in bundle and a `plugin_api.py` router at
   `/api/plugins/<name>/`. Extending it means dropping a directory in
   `HERMES_HOME/plugins/`, not patching Hermes source.
10. **Core publishes no port.** The browser talks to Hermes; the Hermes plugin
   proxies to core over the internal network.

## Stack

| Layer | Tech | Responsibility |
|---|---|---|
| Engine | MT5 + Wine (`src/engine/`) + mt5linux | terminal, execution, market data |
| Control plane | Go (`src/core/`) | gateway, risk, store, recorder, account sync, HTTP API |
| Bridge | Python (`src/bridge/`) | HTTP to RPyC; the only MT5 client |
| Brain | Python (`src/brain/`) | backtest, strategy runner, evaluator, self-improvement, news |
| Agent | Hermes (BYOK) | agent loop, tool calls, chat UI |
| Data | Postgres | orders, fills, samples, configs, audit |
| Dashboard | Hermes dashboard plugin (`src/dashboard/`) | Quant tab; proxies to core via `/api/plugins/quant/*` |

## Layout

```
compose.yaml          one stack: postgres, mt5, bridge, core, brain, runner, news, hermes
src/engine/           MT5/Wine bootstrap (start.sh, healthcheck.sh)
src/bridge/           MT5 HTTP bridge; the only RPyC client
src/core/             Go: gateway, risk, store, recorder, account sync, API
src/brain/            Python: backtest, strategy, runner, evaluator, SIL, news, tests
src/dashboard/        Hermes dashboard plugin: manifest.json, dist/, plugin_api.py
src/tools-plugin/     Hermes agent tools: state, bars, order, close, positions, gate, halt, backtest
src/skills/           agent skill for strategy review (mounted read-only)
data/                 Hermes home, host artifacts
.agents/notes/        decision records (see conventions below)
```

## Commands

```bash
docker compose up -d --build            # full stack
docker compose ps                       # health of every service
docker compose logs -f core             # follow one service
docker compose restart brain            # research plane only

cd src/core && go test ./... && go vet ./   # Go: unit + integration-lite
cd src/brain && python -m unittest discover -s tests -t .   # Python tests
cd src/brain && ruff check .            # lint

scripts/verify/verify.sh                       # stack smoke: config, fail-loud, ports, health
E2E_CONFIRM=yes scripts/test/e2e.sh          # phase 3 e2e (RESETS the local database)
scripts/verify/check-theme.sh                  # dashboard plugin carries no palette
scripts/ops/backup.sh                       # pg_dump into backups/ (keeps 7)
```

Integration tests that need the broker run against a **demo account** and are
opt-in (`RUN_BROKER_TESTS=1`); unit tests never touch the network.

## Verification rules

- Every order-path change: unit test for the three decisions (allow / deny /
  fail-closed) plus an idempotency test (same intent id never places twice).
- Every symbol/cost change: a test that runs against fixture payloads of a
  standard **and** a cent account.
- Every schedule change: a DST test on both a winter and a summer date, in UTC.
- Every strategy change: backtest reproducibility (same config hash + same data
  hash produces an identical equity curve) and a no-lookahead test.
- Before handback: `cd src/core && go test ./...`,
  `cd src/brain && python -m unittest discover -s tests -t .`, and
  `docker compose --env-file .env.example config -q`. Report the actual command
  and exit code, not a summary claim.

## Agent notes

Non-trivial decisions are recorded in `.agents/notes/` using
`{lifecycle}/{class}/{yyyy-mm-dd}-{topic}.md`:

- `proposed/` — not built yet
- `implemented/` — shipped behaviour, written in present tense
- `rejected/` — frozen with the reason it lost

Classes: `feature`, `bug-fix`, `simplification`, `architecture`, `process`,
`testing`. Update the existing note that owns a decision instead of writing a
second one. No index file; the tree is the index.

## Hosting boundary

This stack runs locally and publishes nothing. Reverse proxy, TLS, DNS and
authentication for public traffic are the operator's own compose project, out of
scope here. The only supported local entry point is the Hermes dashboard bound
to loopback.

## Non-negotiables in review

- No secrets in the repo. BYOK keys exist only in `brain`'s environment.
- `brain` never speaks to the MT5 bridge; it calls `core`. Only `core` writes
  order intent.
- No suppression directives and no weakening of linters or tests to make a
  gate pass.
- No silent failure. Every dependency that can be absent must fail loudly at
  startup or at the call site; a skipped subsystem that looks healthy is worse
  than a crash.

## Handback Bell

Right before every handback to the user (done, question, or update), play a
short non-blocking tone (ignore if no audio session):

```sh
ffplay -hide_banner -loglevel error -nodisp -autoexit -f lavfi -i "sine=frequency=880:duration=0.35"
```