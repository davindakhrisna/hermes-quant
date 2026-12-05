# Agent Note: DSH plugin mechanics and what to port to Hermes

Status: proposed

## Problem

The target harness (Hermes) will be heavily customized for an autonomous,
money-touching trading agent: a single writer over the MT5 RPyC bridge, a
deterministic risk gate, an append-only audit trail, and a PnL surface in the
web UI. DSH (DeepSeek Harness) already solves several of the same problems, and
the `dsh-trading-repo` reference checkout (a 23-connector trading terminal built
on DSH; removed from this repository after extraction) was the most complete
worked example available.

That project's product vision is human-in-the-loop (interactive approval, role
presets, Electron shell). Its *plugin mechanics*, not its product surface, are
what this note extracts. Source of every claim: the `dsh-trading-repo`
checkout that used to sit in this workspace; paths below are relative to it.

## Decision

Adopt three mechanisms, reimplemented on Hermes' own extension surface. Do not
vendor or fork DSH.

### 1. Plugin entry contract

A plugin is a package exporting four things (see
`packages/connector-template/src/index.ts:83` and
`packages/base/src/presets.ts:14`):

```ts
export const name = '<unique row id>'
export const inject = ['loader', 'agentPresets']   // service deps resolved before apply
export const Config = Schema.object({ ... })        // defaults live in the schema
export function apply(ctx: Context, config: Config): void
```

`ctx.effect(fn)` ties a registration's lifetime to the plugin, so unload
disposes cleanly. Config defaults are applied only when the module exports
`Config`; a patch row that restates a few keys would otherwise drop every
default (`packages/connector-template/src/dataplane.ts:21-27`).

### 2. Layered composition via patch files

A bundle declares `package.json → dsh.bundle.patch → ./cordis.patch.yml`
(`packages/all/package.json:21-26`). A patch must be **insert-only**; each row
is an entry `{ id, name, config }` (`packages/base/cordis.patch.yml`). The
profile (`dsh.profile.bundles`, ordered) stacks the layers.

Observed failure mode, recorded by that project itself: a bundle that fails to
resolve is **skipped, not fatal**; the process still starts and only prints
`skippedBundles` once (`docs/design/dsh-seam-inventory.md` §A1). Duplicate row
ids collapse silently because the loader builds a table with
`Object.fromEntries` (§A6). Hermes must invert both: fail boot on an
unresolvable layer, and assert *expected bundle set ⊆ loaded set* before the
first session starts.

### 3. One policy choke point

```ts
ctx.on('tools/pre-execute', async (exec, next) => {
  const decision = decide(exec.name, exec.arguments)  // never returns an unconditional allow
  return decision ?? next()
})
```

`packages/base/src/index.ts:94-125`: the gate matches a tool-name regex, treats
only an explicit `dryRun === true` as simulated, and returns `{ kind: 'ask' }`
otherwise. With no approver (headless) the host degrades `ask` to **deny** —
fail-closed by construction.

Classification by tool-name regex is fragile (a newly registered tool that does
not match the pattern is ungated). Port the hook, not the regex: carry a
capability class on the tool object (`effects: ['order']`) and gate on that.
`ctx.on('tools/post-execute', ...)` is the matching audit tap.

### 4. Authority plane (the strongest idea in that repo)

`packages/authority/src/index.ts`: live-trading permission is an Ed25519-signed
document stored **outside every path the agent can write**; the flag inside the
agent-writable preset is demoted to a non-authoritative mirror that can only
*deny*. Every anomaly (missing, unreadable, malformed, bad signature, expired,
not yet valid, unconfigured, plane not isolated) yields `granted=false` with a
machine-readable reason. Revocation is deleting the file; the cache invalidates
on a `stat` fingerprint, not a TTL. No uid semantics ⇒ always deny.

For an autonomous harness the signer need not be human, but the grant must still
be issued out-of-band by a process the agent cannot write, and must carry explicit
bounds: max notional per day, symbol allowlist, expiry, strategy version.

### 5. Order idempotency ledger

`@dshtrading/authority/order-intents` (521 lines) defines the contract worth
copying verbatim: same `intentId` + same payload returns the recorded receipt
and never places a second order; same id with a different payload/provider/
environment/account is rejected as `TRADING_INTENT_CONFLICT`; an unresolved id
stays blocked as unknown until reconciled. This is the exact failure RPyC
timeouts produce (retry ⇒ double position).

## What not to port

Approval UX and `ask` interaction; the 23 connectors; `client-ui-*`,
Electron/Go shells; multi-agent role presets (`docs/design/` role roster);
knowledge graph, i18n, journals, screeners; the silent-skip bundle default.

## Alternatives considered

**Use DSH itself as the harness.** Rejected: its centre of gravity is
interactive human approval plus a GUI stack; the target is a headless
single-agent loop, and its bundle/profile machinery is pinned to a specific DSH
cohort (`0.2.3-alpha.3`) whose API surface we would inherit wholesale.

**Fork Hermes and add trading primitives directly to core.** Rejected as a
first move: every mechanism above fits an extension surface, and a fork pays
rebase cost on each upstream security release. See the fork decision in the
Hermes audit note once the repository is available locally.

**Copy the gate as a list of allowed tool names.** Rejected: an allowlist that
fails open on unknown names inverts the required posture; only an explicit
capability class plus default-deny satisfies fail-closed.

## Risks

- Hermes may expose no pre-execute equivalent. Fallback: every trading tool
  routes through one in-process gateway function, and the gate lives there
  instead. Weaker (an agent-authored plugin could bypass it), so the gateway
  must also require a signed capability token per call.
- Editing the running `dsh-trading` profile is out of scope here; the
  reference checkout is read-only for this investigation.
- Claims above are from source reading only. No runtime behaviour of the DSH
  loader was exercised, and `agent.cordis.yml` preset contents were not
  inspected (deliberately: that plane is not being ported).
