# Agent Note: invariant audit

Status: implemented

## Problem

The ten invariants in AGENTS.md were mostly enforced in code, but two of them
relied on convention: nothing at the database level prevented an in-place
configuration update, and there was no single place recording which invariant is
proven by which check. This note audits all ten and closes the gap.

## Audit

| Invariant | Enforcement | Evidence |
|---|---|---|
| One live workspace | Partial unique index, activation transaction, per-order gateway check | E2E: direct insert of a second live row fails; activation blocked while a position is open |
| Config immutable | No UPDATE path in code, plus trigger `workspace_configs_no_update` (migration 008) | E2E: direct SQL UPDATE is rejected |
| Guardrails human-only | `allow_live` lives in `account_guardrails`; dashboard plugin is the only writer; no agent tool exists | Tool grep shows no settings call; plugin POST toggles it |
| No hardcoded instrument facts | Symbol, tick size/value, contract size, volume limits come from `/api/symbol` at call time | E2E runs BTCUSDm and ETHUSDm through the same code path |
| Time in UTC | `buildSession` anchors to midnight UTC; day baseline uses UTC date | Go test covers winter and summer dates at 13:00 and 05:00 UTC |
| Samples in R | Trades store `r_multiple`; gate aggregates R only | Synthetic 210-trade sample flips the gate to pass with expectancy 0.663R |
| One compose | Only `compose.yaml` exists; no sidecar compose | `docker compose config` is the single entry point |
| Prompts are not enforcement | Risk, gate, halt ownership and sizing are code checks | Risk tests (allow/deny/fail-closed), sizing tests, source-owned resume test |
| Dashboard is a plugin | `src/dashboard` only; no vendor patch is tracked | `git ls-files vendor` is empty |
| Core publishes no port | Compose has no `ports:` for core; plugin proxies over the network | Only 127.0.0.1:3000 and 127.0.0.1:9119 are published |

## Objective checks

- Required environment variables: exactly three (`CUSTOM_USER`, `PASSWORD`,
  `POSTGRES_PASSWORD`). Everything else has a code default.
- News needs no personal key: ForexFactory calendar and public RSS only; no
  `API_KEY` reference exists in the news modules.
- Dashboard contrast: 27 explicit uses of `text-text-primary` /
  `text-text-secondary` and no palette in the bundle.
- Every phase has an E2E assertion in `scripts/e2e.sh`, from order placement to
  backup.

## Change

Migration `008_immutable_config.sql` adds a BEFORE UPDATE OR DELETE trigger on
`workspace_configs`. The E2E suite asserts that a direct SQL update fails. No
other code path needed changing; the absence of an UPDATE statement is now backed
by the database itself.

## Limits

- The core API is unauthenticated on the internal compose network by design; it
  publishes no port. Authentication belongs to the dashboard and to the operator
  boundary.
- Promotion of a proposal and enabling live trading remain human actions.
