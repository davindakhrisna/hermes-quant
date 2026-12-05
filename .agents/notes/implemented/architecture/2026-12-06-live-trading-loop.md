# Agent Note: Live trading loop end to end

Status: implemented

## Problem

The first build could place an order but never finished the trade: positions were
never closed, PnL and R did not exist, the gate had no sample, and nothing stopped
an agent from sending its own lot size. This note records the decisions that close
that loop and the evidence that they hold.

## Decisions

**Risk is owned by the control plane.** `POST /api/intents` requires a stop loss
and ignores the caller's volume. Volume is derived from equity, `risk_pct` and the
stop distance in `internal/sizing`, floored to the symbol step and clamped to the
broker minimum and maximum. Runner, agent tool and dashboard go through the same
path, so a caller cannot buy more risk than the budget allows.

**Intent identity excludes derived fields.** The idempotency hash covers
workspace, symbol, side, risk_pct, SL and TP. Two requests that differ only in the
volume they ask for are the same intent, because the control plane would compute
the same size for both.

**Every exit becomes a trade.** `POST /api/positions/{ticket}/close` asks the
bridge for the fill price, then records `trades` with PnL and R, deletes the
position and adds the PnL to `accounts.day_pnl`. A background monitor compares
ledger positions with broker positions every 20 seconds; when a position
disappears it reads the closing deal (`entry = 1`) and records the same row with
`exit_reason = sl/tp`. Without a closing deal the row is left untouched and logged
rather than guessed.

**Reconciliation never invents data.** `GET /api/reconciliation` matches recorded
fill tickets against broker deal order tickets and excludes balance, credit and
correction deals, so a deposit cannot look like profit.

**Halts have an owner.** `halts` stores a source. The news service may only clear
its own halt; `POST /api/resume` with a non-empty source returns 409 when the
latest halt belongs to someone else. A manual kill switch therefore survives a
calendar event ending.

**Samples are graded, not asserted.** `internal/gate` computes N, expectancy R,
profit factor, max drawdown in R and the last-50 expectancy from closed trades.
Promotion requires 200 trades, expectancy >= 0.15R, PF >= 1.3, drawdown <= 12R and
a non-negative last 50. An empty sample fails with explicit reasons.

**Improvement is quarantined.** Postmortems classify each closed trade; only a
loss beyond -2R counts as a regime shift that permits a rewrite. `propose.py`
runs a deterministic grid (breakout and mean-reversion), takes the best candidate
of each family, and stores quarantined proposals. Promotion is a human action in
the dashboard and creates a new draft workspace; the live configuration is never
mutated.

**News needs no key.** Lane A is the ForexFactory weekly calendar (USD and
multi-currency, high/medium impact) cached for 15 minutes because the public feed
rate-limits. Lane B is public RSS scored by a fixed lexicon and is advisory only;
a missing feed never stops trading.

**Operations are explicit.** `schema_migrations` records each applied file in a
transaction, bars are pruned to the newest 5,000 per symbol/timeframe every 30
minutes, `GET /api/metrics` exposes a health snapshot without publishing a port,
and compose services rotate json-file logs at 10 MB × 3.

## Verification

Observed on 2026-12-06 against the demo account:

- `scripts/e2e.sh`: every assertion green, including a real BTC order with a stored
  stop, server sizing (caller asked 1.0 lot, ledger stored 0.03), close through the
  agent tool, monitor-recorded broker-side exit with `sl/tp`, gate refusal on an
  unproven sample, postmortem idempotence, generator count matching new rows,
  weekly halt and manual resume, and a backup dump;
- `go test ./...`: sizing, trade, gate, breakers, risk, recon, DST session;
- `python -m unittest`: 62 tests including backtest reproducibility, no-lookahead,
  strategy filters, postmortem and freshness;
- `schema_migrations`: 7 of 7 files recorded.

## Limits

- Gate progress needs weeks of market time; nothing can compress 200 trades.
- Promotion and real-money decisions remain human.
- The dashboard runs inside the gateway container (`HERMES_DASHBOARD=1`); two
  containers on one `/opt/data` fight over the runtime profile lock and break the
  chat sidecar.