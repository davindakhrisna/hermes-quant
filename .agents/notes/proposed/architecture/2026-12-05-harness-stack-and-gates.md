# Agent Note: Harness stack, topology, workspace model and evaluation gates

Status: proposed

## Problem

We need one 24/7 unit on a VPS that (a) drives MT5 on an Exness account as the
execution engine and market-data source, (b) runs an intraday M15 quant strategy
in a fixed session window, (c) records every trade with full cost context, and
(d) rewrites the strategy autonomously when a rolling performance gate fails,
with minimal human supervision. Stack, process topology, the unit of experiment
and the gate definition must be fixed together, because each constrains the
others.

## Decision

### Stack

Go for the control plane, Python for the research and strategy plane.

- Go (`core/`): order gateway, risk caps, scheduler, recorder index, HTTP/WS API.
  Chosen for operability (static binary, small footprint, clean restart), not
  for latency: the dominant path cost is broker RTT plus the Python RPyC bridge.
- Python (`brain/`): strategy runner, deterministic evaluator, backtest worker,
  self-improvement loop, news analyzer. Chosen because the MT5 bridge
  (`mt5linux`) is Python and the LLM writes reliable numeric Python.
- Rust: not now; a third toolchain must earn its place with a measured hot path.

### Topology

One compose project, several processes. The MT5/Wine bootstrap is stateful and
slow, so a crash in the research plane must never restart it.

```
compose.yaml
  mt5   : engine/ image (Wine + terminal + mt5linux on 127.0.0.1:8001)
  core  : Go gateway + scheduler + recorder + API
  brain : Python runner, evaluator, self-improvement loop, news, backtest
  web   : dashboard (may be served by core)
```

Volumes: `/config` (MT5 prefix, mt5 only), `/data` (Postgres + parquet),
`/quarantine` (LLM-written strategy candidates; core never reads),
`/authority` (capability grants; brain cannot write).

BYOK credentials live only in `brain`.

### Workspace model

A workspace is the unit of experiment. Its configuration is immutable once
created; changing it means cloning into a new workspace. This keeps every
sample attached to exactly one definition, so no sample set ever mixes two
configurations.

```
workspace (immutable) = instrument + timeframe + session window + target WR/RR + strategy family
  └ strategy_versions v1 → v2 → v3   (mutable through the promotion gate)
```

The gate evaluates the **active strategy version**, not the whole workspace.
Earlier versions keep their own sample and their trade data feeds the
self-improvement knowledge base; they are never merged into the current sample.

Invariant: **at most one workspace is live and allowed to place orders.**
Enforced in three places:

1. Database: partial unique index on `status = 'live'`; activation runs in one
   transaction that archives the previous live workspace.
2. Gateway: every order carries `workspace_id`; the gateway rejects any order
   whose workspace is not the current live one, and fails closed if the check
   cannot be completed.
3. Promotion: a strategy version may only become active when the workspace has no
   open positions, so cut-over cannot half-apply across a live position.

Other workspaces may exist as `draft`, `paper`, `paused` or `archived`.
Backtests and paper runs are allowed on non-live workspaces; only order
placement is exclusive.

Agents may propose a workspace (created as `draft`); only a human can promote it
to `live`. That is the gate that stays human while everything else automates.

### Settings planes

| plane | contents | mutable | authority |
|---|---|---|---|
| Account guardrails | daily/weekly DD, hard-kill DD, max positions, max margin | yes, tighten-only without review | human, dashboard |
| Workspace config | instrument, TF, session, target WR/RR, strategy family | no, clone to change | human at creation |
| Strategy version | code and parameters | yes, through promotion gate | self-improvement loop |
| Presentation | dashboard layout, theme | free | any |

Metrics are expressed in R (risk multiples), not percent of equity, so a change
in position sizing does not invalidate a sample.

Operational limits (backtest parallelism, CPU, disk) are deployment decisions and
are deliberately not hardcoded: operators size them for their own VPS.

### Evaluation gate

Reward:risk and win-rate target are per-workspace settings. The gate is
expectancy-based; win rate is a diagnostic, never the trigger.

```
window = last 200 closed trades of the active strategy version, or 8 weeks

rewrite only when ALL hold:
  N >= 200
  expectancy < target (default 0.15R after costs)
  profit factor < 1.3
  and (max drawdown > review threshold OR last 50 trades negative)

no rewrite when:
  expectancy >= target
  N < 200 (insufficient evidence; DD breakers still apply)
  the drop is inside the confidence interval

breakers, independent of the gate:
  per-trade risk configurable, default 0.5% equity
  daily loss default 3%        -> stop for the day
  weekly loss default 8%       -> stop until review
  review drawdown default 12%  -> forced review
  hard-kill drawdown default 20% -> flatten, halt, status killed
```

Resume after a hard kill: automatic at the next session, except a second kill
within five trading days requires a human. Drawdown threshold is
dashboard-configurable and lives in the account-guardrail plane, so an agent
cannot raise its own budget.

Why N >= 200: with a 1:2 payoff the per-trade outcome has standard deviation
~1.47R, so N=100 leaves a 95% interval of roughly ±0.29R. A strategy at the
0.15R target is indistinguishable from zero at N=100; at N≈220 it clears t≈2.

### Consistency checker for WR x RR

`p_breakeven = 1 / (1 + R)` before costs, `(1 + c) / (1 + R)` with cost c in R.
The dashboard computes implied expectancy `p * R - (1 - p)` and the break-even
win rate live, then:

- blocks physically invalid input (WR > 100%, R <= 0, DD > 50%, risk/trade > 2%,
  session outside the symbol's trading hours, duplicate config hash);
- blocks `R < 0.7` because spread makes low-R shapes structurally negative;
- warns when implied expectancy exceeds 0.5R/trade, when WR >= 65% with R >= 1.5,
  or when WR is within 2 points of break-even.

### Scope

Instrument: NASDAQ index CFD reached through MT5, not an exchange futures
contract. Model contract size, tick value, margin rate, dynamic spread,
commission profile, and swap if a position is held through broker rollover. With
an intraday session, positions close before rollover by design, so swap is near
zero by construction.

Brokers name the same instrument differently (`USTEC`, `NAS100`, `US100`,
`NAS100.a`, and cent-account variants such as `USTEC.c`), so the symbol string is
a **per-workspace setting**, not a constant. The workspace stores both the broker
symbol and a canonical instrument tag used for reporting.

Cent accounts are the trap worth naming: balance is scaled by 100, contract size
and tick value differ from the standard account, and the suffix carries no
guarantee. Nothing may be inferred from the symbol name. At creation the symbol
is validated against live data:

- `symbol_info()`: exists, tradable, exposes `contract_size`, `tick_size`,
  `tick_value`, `volume_min/step`, swap fields, and enough history for backtest.
- `account_info()`: currency, leverage, equity basis.
- `order_calc_margin()` on a probe order: margin must come back non-null, so a
  cent account or an unusual contract size fails at creation rather than at the
  first live order.
- Risk per trade is always computed as
  `volume * (stop_distance / tick_size) * tick_value / equity`, never from a
  hardcoded pip value.

Style: intraday on M15 by default. Timeframe, session window and targets are
per-workspace settings; M1 and scalp stay possible but out of the reviewed scope.

### Prompt packs (skills) from dsh-trading

Three of the sixteen skills in the removed `dsh-trading-repo` checkout carry transferable
method, and are ported as versioned English prompt fragments bound to specific
loop steps rather than left for the model to remember:

| port | source | bound to |
|---|---|---|
| Strategy archetypes + failure modes | `trading-strategy-paradigms` | strategy-author step |
| Backtest metric reading + overfit traps | `trading-strategy-paradigms` §2-3 | promotion-gate explanation |
| Pre-order risk checklist (rewritten for index CFD) | `global-risk-checklist` | pre-order validation, mirrored as code checks |
| Evidence contract (grade / verdict / anchor) | preset prefix in `packages/base/src/presets.ts` | postmortem output schema |

Not ported: connector-specific checklists (Chinese futures, A-share, HK, crypto),
journal and weekly-plan skills, company and instrument research, content insight,
knowledge curation, release and UI skills. They assume tools and markets this
harness does not have, and their length costs context on every step.

Enforcement never lives in a prompt pack. A rule that exists only in a skill file
is a suggestion the model may skip; the same rule must exist as a code check or
it is not a rule.

### Session time

Sessions are stored in UTC and displayed in the user's timezone (default WIB,
GMT+7). They are **never** stored in broker time: MT5 server time follows its own
DST rule (GMT+2/+3), so a hardcoded broker hour drifts twice a year. The
scheduler converts UTC -> broker time per trading day and records both stamps on
every bar, order and fill.

Default session: 14:00-23:00 WIB = 07:00-16:00 UTC = 15:00-24:00 broker time
(GMT+2 in winter).

Windows where end < start cross midnight and are supported; the trading day
boundary is the session start, not midnight, so the daily loss breaker resets at
session open. Friday close and weekend gaps remain explicit calendar exceptions.

### News policy

Tiered, and split into two independent actions (stop opening vs flatten):

| tier | example | stop new entries | flatten |
|---|---|---|---|
| T1 | FOMC, CPI, NFP | T-120 min | optional: T-15 min if size > threshold |
| T2 | PMI, retail sales, claims | T-30 min | no |
| T3 | minor | no halt | no |

Halt is account-wide: a workspace cannot opt out of a T1 blackout, because the
risk is market-level. Resume requires 30 minutes AND normalised volatility
(ATR5 < 1.5x ATR20 and spread < 2x median), not the clock alone.

## Alternatives considered

**Mutable workspace settings.** Rejected: editing a live workspace collapses two
configurations into one sample and makes the gate meaningless.

**Several live workspaces in parallel.** Rejected: one account means one margin
pool and one correlated exposure; parallel workspaces multiply risk invisibly and
inflate the multiple-testing problem. One live is a discipline invariant, not a
performance limitation.

**Win-rate trigger (>= 80% leaves the strategy alone).** Rejected on arithmetic:
at 1:2 any win rate above 33% is profitable, and an 80% win rate with a tiny
average win and one large loss is the classic ruin shape.

**Rust/Go end to end for speed.** Rejected: the bottleneck is broker round-trip
plus the Python bridge.

**Single container for everything.** Rejected: a research-plane crash would
restart the Wine prefix and drop the terminal session.

## Risks

- 20% drawdown is a large budget for an unsupervised system; the nested breakers
  at 3/8/12% are what actually protect the account.
- Trade frequency is unknown; at 1-3 trades/day on M15, 200 trades takes months.
  The 8-week ceiling exists so the gate still fires on slow strategies.
- Instrument naming, contract size and swap semantics must be read from
  `symbol_info()` at runtime; a hardcoded value becomes a silent PnL bug.
- Sequential testing across months (many strategy versions) inflates false
  positives even with a single live workspace; the promotion gate needs a
  multiple-testing penalty.
- Until quarantine + walk-forward + paper gates exist, the self-improvement loop
  must stay disabled.
