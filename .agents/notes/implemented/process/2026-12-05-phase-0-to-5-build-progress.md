# Agent Note: Phase 0-5 build progress

Status: implemented

## Problem

The plan described phases 0 to 11 but none of it existed as code. This note
records what is actually built, how it is verified, and exactly where work stops
until operator access or a Hermes artifact arrives.

## What exists now

- one compose stack (postgres, mt5, core, brain, hermes, hermes-dashboard);
  nothing publishes a port; Hermes services sit behind the hermes profile;
- Go control plane with the single-live workspace invariant enforced three ways
  (partial unique index, activation transaction, per-order gateway check),
  idempotency on intent keys, fail-closed risk checks, and a fake broker for
  local end-to-end runs;
- Postgres schema with workspaces, immutable configs, intents, fills and
  positions; migrations run idempotently at startup;
- Python backtest engine: signals at bar close, fill at next open, spread,
  commission and stop-before-target pessimism, walk-forward ready;
- Donchian breakout reference strategy with an ATR stop;
- Hermes dashboard plugin (manifest, theme-neutral IIFE bundle, FastAPI router
  proxying to core) plus a check that it carries no palette;
- scripts: verify.sh (stack smoke), e2e.sh (phase 3 invariants), check-theme.sh.

## Verification

Run and observed green on 2026-12-05:

- core go test: risk and gateway suites pass;
- brain unittest: 6 tests pass (reproducibility, next-open fill, no future bars,
  cost monotonicity, stop-first, bounded metrics);
- scripts/verify.sh: config, fail-loud, no ports, postgres, core, brain, theme;
- scripts/e2e.sh: 14 assertions including duplicate config rejection, idempotent
  replay, conflicting payload rejection, activation blocked while positions are
  open, archived workspace cannot trade, second live workspace rejected by the
  database.

## Hard walls

1. MT5 demo login inside the engine container. Phase 1 needs a logged-in demo
   account, hedging mode and the broker's exact NASDAQ symbol
   (USTEC / USTEC.c / NAS100 ...). No code can infer these.
2. Hermes image. ghcr.io/nousresearch/hermes-agent:latest and
   nousresearch/hermes-agent:latest both resolve as unavailable, and upstream
   builds from its own Dockerfile. Phase 5 needs either a source checkout to
   build or the operator's intended image reference.
3. Real broker adapter. The RPyC adapter, swap/commission from statement and
   reconciliation are phase 6-7 work; they need (1).

## Alternatives considered

Waiting for a full schema before writing the gateway was rejected: the invariant
is the risky part and it is now proven by a database constraint, not by prose.

## Later increments (same day)

- MT5 HTTP bridge (`src/bridge`) is the only RPyC client; core reaches it over the
  compose network.
- Recorder writes real M15 bars from the bridge into Postgres; `GET /api/bars`
  serves them and `scripts/verify.sh` asserts at least one bar exists.
- Account sync mirrors broker equity every 30s, resets the day baseline, and trips
  a hard kill (halt + flatten) at the configured drawdown.
- `POST /api/halt` and `POST /api/resume` are the kill switch; intents are rejected
  while halted.
- Dry runs never reach the broker: they record a synthetic receipt and no position.
- Brain gained a runner (bar-close signal to intent), an evaluation gate
  (expectancy/PF/drawdown, 200-trade minimum), an outcome classifier for the
  self-improvement loop, and a deterministic news blackout calendar service.
- Hermes gained a `mt5-tools` plugin (state, bars, gated order, halt) and it is
  enabled; the handlers were exercised against the live control plane.

Verification on 2026-12-05: core tests pass, 30 Python tests pass, e2e passes 15
assertions, verify.sh passes every check including bridge health, recorded bars,
dashboard plugin registration and proxied state.
