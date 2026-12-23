#!/usr/bin/env bash
# Read-only E2E verifying the manual BTCUSD/USTEC strategy reset kept the
# live workspace untouched and produced fresh passing paper strategies.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "strategy-reset-e2e: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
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

state_snapshot() {
	core_get /api/state | jq -cS '{live_workspace_id,open_positions,trades,day_pnl,paused}'
}

state_before="$(state_snapshot)"
canonical_json="$(core_get /api/canonical-symbols)"
workspaces_json="$(core_get /api/workspaces)"

printf '%s' "$workspaces_json" | jq -e '
	([.workspaces[] | select(.status == "live")]) as $live |
	($live | length == 1) and
	($live[0].instrument == "XAUUSD") and
	($live[0].symbol == "XAUUSD")
' >/dev/null || fail "live workspace is not the untouched XAUUSD slot"
pass "live XAUUSD workspace is untouched"

printf '%s' "$workspaces_json" | jq -e --argjson canonical "$canonical_json" '
	def broker($inst):
		([$canonical.symbols[] | select(.canonical == $inst) | .broker_symbol][0]);
	([.workspaces[] | select(.status == "paper" and .instrument == "BTCUSD")]) as $btc |
	([.workspaces[] | select(.status == "paper" and .instrument == "USTEC")]) as $ustec |
	($btc | length == 1) and
	($ustec | length == 1) and
	($btc[0].symbol == broker("BTCUSD")) and
	($ustec[0].symbol == broker("USTEC"))
' >/dev/null || fail "BTCUSD and USTEC do not each have one canonical paper workspace"
pass "BTCUSD and USTEC each have a fresh canonical paper workspace"

btc_id="$(printf '%s' "$workspaces_json" | jq -r '.workspaces[] | select(.status == "paper" and .instrument == "BTCUSD") | .id')"
ustec_id="$(printf '%s' "$workspaces_json" | jq -r '.workspaces[] | select(.status == "paper" and .instrument == "USTEC") | .id')"

replay_json="$(core_get '/api/replay-tests?status=all')"
for entry in "BTCUSD:$btc_id" "USTEC:$ustec_id"; do
	label="${entry%%:*}"
	ws_id="${entry##*:}"
	printf '%s' "$replay_json" | jq -e --argjson id "$ws_id" '
		([.replay_tests[] | select(.workspace_id == $id)] | sort_by(.id) | last) as $latest |
		($latest != null) and
		($latest.status == "passed") and
		(($latest.metrics.n // 0) >= 200)
	' >/dev/null || fail "latest replay test for $label workspace #$ws_id did not pass with 200 trades"
	pass "$label paper workspace #$ws_id passed replay"
done

tracks_json="$(core_get /api/paper-tracks)"
for entry in "BTCUSD:$btc_id" "USTEC:$ustec_id"; do
	label="${entry%%:*}"
	ws_id="${entry##*:}"
	printf '%s' "$tracks_json" | jq -e --argjson id "$ws_id" '
		any(.paper_tracks[]; .workspace_id == $id and .status == "running")
	' >/dev/null || fail "$label workspace #$ws_id has no running paper track"
	pass "$label paper track #$ws_id is running"
done

cursors_json="$(core_get /api/replay/cursors)"
printf '%s' "$cursors_json" | jq -e '
	([.cursors[].symbol] | sort) == ["BTCUSD", "NDX100", "XAUUSD"]
' >/dev/null || fail "replay cursors contain non-canonical symbols"
pass "replay cursors cover canonical symbols only"

broker_json="$(core_get /api/broker)"
printf '%s' "$broker_json" | jq -e '
	(.healthy == true) and
	([.warnings[]? | select(.code == "symbol_unresolved" or .severity == "error")] | length == 0)
' >/dev/null || fail "broker status unhealthy after strategy reset"
pass "broker status healthy without unresolved/error warnings"

[[ "$(state_snapshot)" == "$state_before" ]] || fail "/api/state changed during read-only reset E2E"
pass "read-only reset E2E left execution state untouched"

printf 'ok  manual BTCUSD/USTEC strategy reset verified\n'
