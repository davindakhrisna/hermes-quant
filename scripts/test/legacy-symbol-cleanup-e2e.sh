#!/usr/bin/env bash
# Read-only E2E regression for legacy broker-symbol cleanup. Verifies every
# workspace-facing API and data table reports resolved canonical broker
# symbols, viability works for the live workspace, and execution state stays
# untouched.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "legacy-symbol-cleanup-e2e: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
if docker compose version >/dev/null 2>&1; then
	DC=(docker compose --env-file "$ENV_FILE")
else
	DC=(docker-compose --env-file "$ENV_FILE")
fi

pass() { printf 'pass  %s\n' "$*"; }
fail() {
	printf 'FAIL  %s\n' "$*" >&2
	exit 1
}

core_get() {
	"${DC[@]}" exec -T core curl -sS --max-time 20 "http://127.0.0.1:8080$1"
}

psql_t() {
	"${DC[@]}" exec -T postgres sh -c "
		psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"\$1\"
	" sh "$1"
}

state_snapshot() {
	core_get /api/state | jq -cS '{halted,live_workspace_id,open_positions,trades,day_pnl,paused}'
}

state_before="$(state_snapshot)"

canonical_json="$(core_get /api/canonical-symbols)"
printf '%s' "$canonical_json" | jq -e '
	(.symbols | length == 3) and
	all(.symbols[]; .resolved == true and (.broker_symbol | length > 0))
' >/dev/null || fail "canonical symbols are not fully resolved"
pass "canonical symbol mappings are resolved"

workspaces_json="$(core_get /api/workspaces)"
printf '%s' "$workspaces_json" | jq -e --argjson canonical "$canonical_json" '
	all(.workspaces[];
		. as $w |
		any($canonical.symbols[]; .canonical == $w.instrument and .broker_symbol == $w.symbol)
	)
' >/dev/null || fail "/api/workspaces exposed a non-canonical broker symbol"
pass "/api/workspaces exposes canonical broker symbols for every workspace"

paper_json="$(core_get /api/paper-tracks)"
printf '%s' "$paper_json" | jq -e --argjson canonical "$canonical_json" '
	all(.paper_tracks[];
		.workspace as $w |
		any($canonical.symbols[]; .canonical == $w.instrument and .broker_symbol == $w.symbol)
	)
' >/dev/null || fail "/api/paper-tracks exposed a non-canonical broker symbol"
pass "/api/paper-tracks exposes canonical broker symbols"

replay_json="$(core_get '/api/replay-tests?status=all')"
printf '%s' "$replay_json" | jq -e --argjson canonical "$canonical_json" '
	all(.replay_tests[];
		.workspace as $w |
		any($canonical.symbols[]; .canonical == $w.instrument and .broker_symbol == $w.symbol)
	)
' >/dev/null || fail "/api/replay-tests exposed a non-canonical broker symbol"
pass "/api/replay-tests exposes canonical broker symbols"

live_symbol="$(core_get /api/workspace | jq -r '.symbol')"
viability_json="$(core_get /api/account/viability)"
printf '%s' "$viability_json" | jq -e --arg symbol "$live_symbol" '
	(.viable == true) and (.symbol == $symbol) and (.status != "no_broker")
' >/dev/null || fail "/api/account/viability failed for live symbol $live_symbol"
pass "/api/account/viability works for live symbol $live_symbol"

for table in bars replay_cursors paper_trades replay_trades; do
	legacy_symbols="$(psql_t "
		SELECT COALESCE(string_agg(DISTINCT symbol, ',' ORDER BY symbol), '')
		FROM $table
		WHERE symbol NOT IN (
			SELECT broker_symbol FROM canonical_symbols
			WHERE broker_symbol IS NOT NULL AND btrim(broker_symbol) <> ''
		)
	")"
	[[ -z "$legacy_symbols" ]] || fail "$table still contains legacy symbols: $legacy_symbols"
	pass "$table contains only canonical broker symbols"
done

broker_json="$(core_get /api/broker)"
printf '%s' "$broker_json" | jq -e '
	(.healthy == true) and
	([.warnings[]? | select(.code == "symbol_unresolved" or .severity == "error")] | length == 0)
' >/dev/null || fail "broker status unhealthy after symbol cleanup"
pass "broker status healthy without unresolved/error warnings"

[[ "$(state_snapshot)" == "$state_before" ]] || fail "/api/state changed during read-only cleanup E2E"
pass "read-only cleanup E2E left execution state untouched"

printf 'ok  legacy broker-symbol cleanup verified\n'
