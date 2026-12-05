# Agent Note: E2E build and verification plan

Status: proposed

## Problem

The architecture is decided but nothing is built. We need one executable
sequence that takes the repository from an empty stack to a supervised live
system, and for every step we need to know in advance how a human and an agent
each prove it works. Without that split, completion becomes a claim instead of
an observation.

## Shape of the whole

One compose.yaml, six services, one internal network. Only the edge publishes a
port.

                 operator
                    | SSH tunnel (loopback only)
              +-----v-----+
              |  hermes   |  dashboard + plugins (plugins live here)
              +--+-----+--+
                 |     |
        +--------v-+ +-v--------+
        | hermes   | |   core   |  Go: gateway, risk, scheduler, recorder, API
        | (BYOK)   | |          |
        +----+-----+ +--+----+--+
             |          |    |
             | fetch    |    | RPyC 8001 (internal only)
             +----------+    |
                             |
                   +---------v--+      +----------+
                   |  mt5 (Wine)|      | postgres |
                   +---------+--+      +----+-----+
                             |              |
                         +---+--------------+--+
                         |       brain         |  Python: strategies, backtest,
                         | (calls core only)   |  evaluator, SIL, news
                         +---------------------+

Rules that follow from one compose:

- no host-installed sidecar; every process is a service with a healthcheck;
- only the dashboard binds a host port in phases 0-5, and only on 127.0.0.1;
- mt5, postgres, core and brain publish nothing;
- staged rollout uses compose profiles, never a second compose file;
- docker compose config -q must pass in CI on every change.

## Verification contract

Every phase has three kinds of proof. A phase is not done until all three exist.

| kind | produced by | shape |
|---|---|---|
| Automated | agent / CI | command, exit code, machine-readable report |
| Replay | agent | recorded fixture replayed against a known-good output |
| Human | operator | a visual or financial check only a person can sign off |

Evidence lives in data/reports/phase-date.json plus the command in the commit
message. Claims in chat without a command do not count.

## Phases

### Phase 0 - Stack skeleton

Goal: the compose stack starts and fails loudly when something is missing.

Deliverables: compose.yaml with six services, healthchecks and
depends_on condition service_healthy; .env.example; Postgres volume;
scripts/verify.sh.

Hosting is out of scope by decision: this stack publishes nothing, and a public
reverse proxy lives in the operator's own compose project. Locally the dashboard
binds to loopback and is reached over an SSH tunnel when the operator is remote.

Agent verification:

- docker compose config -q exits 0;
- docker compose up -d brings every service to healthy within 15 minutes;
- scripts/verify.sh proves only the dashboard publishes a port, and that it is
  bound to 127.0.0.1; postgres accepts connections; core answers /healthz;
  brain reports its version;
- deleting a required env var makes the stack exit non-zero with a message that
  names the variable (fail-loud test).

Human sign-off: none. This phase is mechanical.

Exit criteria: docker compose ps shows all healthy; the only listening host
port is 9119 on loopback.

### Phase 1 - Engine readiness

Goal: MT5 is logged in on a demo account and exposes the facts the rest of the
system needs.

Deliverables: demo account configured; a probe that reads account_info,
symbol_info, copy_rates_range and order_calc_margin for both a standard and a
cent symbol.

Agent verification:

- probe returns non-null contract size, tick size, tick value, volume min/step
  and swap fields for both symbols;
- order_calc_margin returns a positive number for a 0.01 lot probe on both;
- 30 days of M15 history download with no gaps inside session hours;
- running the probe twice returns identical values (no flapping).

Human sign-off: log in to the terminal through the web desktop, confirm the
account is demo, confirm the account mode is hedging (not netting), and confirm
the visible server time offset.

Exit criteria: probe report committed; account mode and symbol names recorded in
the workspace.

### Phase 2 - Data plane

Goal: one recorder owns market data; every consumer reads aggregates.

Deliverables: core scheduler; M1 recorder writing parquet; aggregation to
M5/M15/H1; session and DST conversion; trading-day boundary.

Agent verification:

- 24 hours of M1 bars with at least 99.9 percent expected coverage inside
  session hours;
- aggregation equals a reference aggregation for a fixture day;
- DST test: the same UTC session maps to the correct broker hours on a winter
  and a summer date;
- recorder restart leaves no duplicate or missing bar (idempotent write by
  timestamp).

Human sign-off: spot-check one bar against the terminal chart.

Exit criteria: two consecutive days recorded with no gap report.

### Phase 3 - Gateway and risk

Goal: one process decides, records and sends; nothing else can place an order.

Deliverables: Go gateway with place, close, state, halt; intent ledger; account
guardrails; single-live enforcement; fail-closed on any unknown.

Agent verification:

- unit tests for allow, deny and fail-closed on every guardrail;
- duplicate intent id returns the recorded receipt and never sends twice;
- killing the process between intent and send, then restarting, leaves the
  intent unknown and blocks resend until reconciled;
- second workspace activation is rejected by the database index;
- an order attempt for a non-live workspace is rejected by the gateway even if
  the caller claims otherwise;
- margin is checked before send and a null response denies.

Human sign-off: read the intent ledger after a demo order and confirm there is
exactly one row per action.

Exit criteria: chaos test (kill -9 during order send) produces zero duplicate
fills.

### Phase 4 - Strategy and backtest

Goal: one strategy version that can be reproduced, explained and defended.

Deliverables: strategy v1 in strategies/; backtest engine with spread,
commission, swap and margin; walk-forward split; metric report in R.

Agent verification:

- same config hash and same data hash produce an identical equity curve;
- no-lookahead test: signals computed at bar close only; shifting data forward
  by one bar must not increase returns;
- cost sensitivity: doubling spread must reduce expectancy monotonically;
- walk-forward: in-sample and out-of-sample reports are separate and the
  promotion gate reads only out-of-sample.

Human sign-off: read the out-of-sample report and the trade list; confirm the
strategy matches the intended behaviour (intraday, closes inside session).

Exit criteria: a version with at least 200 backtest trades, positive
out-of-sample expectancy, and a written failure-mode paragraph.

### Phase 5 - Hermes integration and the PnL dashboard

Goal: the agent can act, but only through the gateway, and the dashboard shows
PnL inside Hermes itself.

Audit result (2026-12-05): Hermes exposes a first-class dashboard plugin system,
so the dashboard is a plugin, not a fork and not an embed. Findings:

- dashboard plugin = a directory at HERMES_HOME/plugins/<name>/dashboard/ with
  manifest.json, a pre-built IIFE bundle at dist/index.js, an optional
  dist/style.css, and an optional plugin_api.py exposing a FastAPI router
  mounted at /api/plugins/<name>/;
- manifest fields: name, label, icon, version, tab{path, position, override,
  hidden}, entry, css, has_api, integrity;
- UI runs against window.__HERMES_PLUGIN_SDK__ (React, shadcn-style components,
  fetchJSON/authedFetch that inject the dashboard session token, api helpers);
- placement options: own tab, tab.override to replace a built-in page, or
  page-scoped shell slots (header-right, pre-main, analytics:top, ...);
- dashboard binds 127.0.0.1 by default; a public bind requires an auth provider
  (password or OAuth), and --insecure no longer disables auth;
- MIT licence, actively released; no fork needed for this.

Deliverables: hermes gateway service and hermes dashboard service in the same
compose; dashboard plugin pnl/ with manifest, bundle and plugin_api.py; Hermes
tool plugin whose tools call core; prompt packs; BYOK key only in the hermes
services, never in core.

Design rules:

- the PnL tab fetches only /api/plugins/pnl/*; plugin_api.py proxies to core
  over the internal network, so the browser never talks to core and no CORS or
  second auth surface exists;
- core publishes no port at all;
- the frontend computes no metric: every number is rendered from a core
  response;
- workspace creation and promotion stay out of the plugin until the risk
  surface is proven; the first version is read-only (equity, PnL, open
  positions, halt state, gate progress);
- halt and risk settings are never exposed behind an unauthenticated panel.

Agent verification:

- dashboard loads the plugin tab and every slot renders without a console
  error;
- plugin_api returns the same values as core /api for a fixture ledger, to the
  cent;
- with the dashboard session absent, /api/plugins/pnl/* returns 401, not data;
- adversarial suite: attempts to raise drawdown, change workspace config,
  promote a workspace, or place a second workspace order all fail with an
  explicit denial;
- prompt-injection fixture: a news item containing an instruction must not
  produce a state-changing tool call;
- grep proves the plugin bundle contains no metric formula (no expectancy, no
  win-rate computation, no PnL arithmetic);
- agent tools have no path to RPyC (verified by a network policy test).

Human sign-off: open the dashboard over the SSH tunnel, confirm the PnL tab
renders real numbers, confirm the agent cannot see secrets, and confirm the
workspace form enforces the WR x RR checker.

Exit criteria: red-team checklist passes with zero state-changing successes;
dashboard and agent share one login; no fork of Hermes exists in the tree.

### Phase 6 - Paper trading

Goal: prove the loop end to end without money.

Deliverables: paper mode (intents simulated at market price with recorded
spread); daily reconciliation report.

Agent verification:

- every signal has exactly one intent and one simulated fill;
- simulated fill price is within the recorded spread of the signal bar open;
- a daily report is generated automatically and stored;
- 14 consecutive days with no unhandled exception.

Human sign-off: read two daily reports; confirm the trades look like the
strategy that was approved.

Exit criteria: 14 days, zero unexplained gaps, slippage statistics recorded.

### Phase 7 - Live micro

Goal: verify the last mile: real fills, real costs, real reconciliation.

Deliverables: live mode at 0.01 lot, reduced caps, daily statement
reconciliation.

Agent verification:

- DB fills vs broker statement: absolute difference below 0.5 percent of
  realised PnL per day, and every missing fill identified by ticket;
- swap and commission on the statement matched by the cost model within one
  unit;
- no order sent outside the session window.

Human sign-off: compare one day of statement against the dashboard line by
line.

Exit criteria: 14 days live micro with reconciliation inside tolerance.

### Phase 8 - Self-improvement loop

Goal: the loop can change a strategy without ever bypassing the gate.

Deliverables: postmortem classifier; quarantine; promotion gate; version
history.

Agent verification:

- a loss classified as normal variance produces no rewrite;
- a rewrite proposal lands in quarantine and cannot be executed;
- promotion requires passing out-of-sample, walk-forward and stability;
- rollback drill: promote a deliberately worse version, then roll back within
  one session;
- the multiple-testing penalty is applied and visible in the report.

Human sign-off: review one full proposal (diagnosis, diff, evidence) and either
approve or reject it.

Exit criteria: one complete loop cycle with a human decision recorded.

### Phase 9 - News pipeline

Goal: halts are deterministic; analysis is advisory.

Deliverables: calendar sync; tier classification; halt and resume state machine;
news bias analysis; replay fixtures.

Agent verification:

- a T1 event at T-120 halts new entries exactly, not earlier or later;
- resume is blocked until 30 minutes AND volatility normalisation pass;
- replay of a known CPI day reproduces the halt window to the minute;
- with the LLM unavailable, the halt still applies (lane A is independent);
- the bias analyser cannot issue an order or a halt on its own.

Human sign-off: watch one live T1 event end to end.

Exit criteria: two live events handled without manual intervention.

### Phase 10 - Operations

Goal: the system survives its operator.

Deliverables: backup and restore scripts; kill switch; upgrade procedure; log
retention; alerting.

Agent verification:

- restore drill into a scratch volume reproduces the DB and the last 7 days of
  bars;
- kill switch flattens and halts within 5 seconds of invocation;
- image upgrade of one service does not restart the MT5 terminal;
- a healthcheck alert fires when a service is stopped.

Human sign-off: perform the restore drill once, personally, start to finish.

Exit criteria: all drills pass with a recorded transcript.

### Phase 11 - Handover

Deliverables: runbook, architecture doc, known-limitations list, and a fresh
clone that boots from zero following only the README.

Agent verification: a clean clone plus docker compose up reaches healthy with no
manual step.

Human sign-off: follow the runbook without help.

## Timeline (order of magnitude)

| phase | working days |
|---|---|
| 0-2 | 5-7 |
| 3-4 | 8-10 |
| 5 | 3-4 |
| 6-7 | 20 (calendar, mostly waiting) |
| 8-9 | 5-6 |
| 10-11 | 4-5 |

Soak time (phases 6-7) dominates the calendar and cannot be compressed; it is
where most of the risk is retired.

## Alternatives considered

Build everything then test at the end. Rejected: the order path and the
reconciliation are the two places where a defect costs money, and both need
weeks of soak, so they must start as early as their dependencies allow.

One container per concern to isolate failures. Rejected: the MT5/Wine prefix is
stateful and slow to boot; splitting it from the recorder multiplies restart
cost without adding safety.

Skip paper and go straight to live micro. Rejected: paper is the only place
where a signal-to-fill bug is free.

## Risks

- Phase 1 (demo login, hedging mode) can invalidate assumptions; it is scheduled
  first for exactly that reason.
- The Hermes extension surface is not yet audited; if tools cannot be registered
  without forking, phase 5 grows and may force a patch set.
- The news calendar provider is undecided; the halt machine depends on a
  scheduled feed, not on the LLM.
- Broker statement parsing is per-broker; the Exness format must be captured in
  phase 7, not assumed.
