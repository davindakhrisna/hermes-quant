#!/usr/bin/env bash
# Prove the Hermes agent can load the strategy skill and call the backtest tool.
# Read-only: the prompt forbids orders and workspace changes.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

out=$(bash scripts/agent/agent.sh "Use the strategy-architect skill if it is available. Then call quant_backtest_wfo with symbol BTCUSDm, timeframe M1, family scalp-momentum, params fast=3 slow=8 stop_atr=1.0 reward_ratio=1.0, limit=500. Reply with exactly: skill=yes|no oos_n=<n> oos_expectancy=<value>. Never place orders and never modify workspaces." 2>/dev/null | tail -5)
echo "$out"
grep -q 'skill=yes' <<<"$out" || {
	echo "agent-smoke: skill was not used" >&2
	exit 1
}
grep -Eq 'oos_n=[0-9]+' <<<"$out" || {
	echo "agent-smoke: backtest metrics missing" >&2
	exit 1
}
echo "agent-smoke: ok"
