#!/usr/bin/env bash
# Safe E2E for canonical symbol refresh: exercises the admin-only refresh route
# and asserts that execution/order/position/trade state is unchanged.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "broker-refresh-e2e: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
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

core_post_admin() {
	local path="$1" body="$2"
	"${DC[@]}" exec -T core sh -c "
		curl -sS --max-time 30 -X POST \
			-H 'Content-Type: application/json' \
			-H \"X-Admin-Token: \$CORE_ADMIN_TOKEN\" \
			--data \"\$1\" \"http://127.0.0.1:8080\$2\"
	" sh "$body" "$path"
}

core_post_unauth_status() {
	local path="$1" body="$2"
	"${DC[@]}" exec -T core sh -c "
		curl -sS --max-time 20 -o /dev/null -w '%{http_code}' \
			-X POST -H 'Content-Type: application/json' \
			--data \"\$1\" \"http://127.0.0.1:8080\$2\"
	" sh "$body" "$path"
}

psql_t() {
	"${DC[@]}" exec -T postgres sh -c "
		psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"\$1\"
	" sh "$1"
}

state_snapshot() {
	core_get /api/state | jq -cS '{halted,live_workspace_id,open_positions,trades,day_pnl,gate_target,bootstrap_ready,paused}'
}

positions_snapshot() {
	core_get /api/positions | jq -cS .
}

trades_snapshot() {
	core_get /api/trades | jq -cS .
}

pnl_snapshot() {
	core_get /api/pnl | jq -cS .
}

trade_db_snapshot() {
	psql_t "SELECT 'fills='||count(*) FROM fills
		UNION ALL SELECT 'intents='||count(*) FROM intents
		UNION ALL SELECT 'positions='||count(*) FROM positions
		UNION ALL SELECT 'trades='||count(*) FROM trades
		ORDER BY 1;"
}

broker_settings_snapshot() {
	psql_t "SELECT trading_mode||'|'||tz_offset_seconds||'|'||tz_dst_zone
		FROM broker_settings WHERE id = 1;"
}

symbols_snapshot() {
	core_get /api/canonical-symbols | jq -cS '[.symbols[] | {canonical,broker_symbol,resolved,manual}]'
}

state_before="$(state_snapshot)"
positions_before="$(positions_snapshot)"
trades_before="$(trades_snapshot)"
pnl_before="$(pnl_snapshot)"
db_before="$(trade_db_snapshot)"
settings_before="$(broker_settings_snapshot)"
symbols_before="$(symbols_snapshot)"

if [[ -z "$settings_before" ]]; then
	fail "broker_settings row missing before refresh"
fi

admin_configured=$("${DC[@]}" exec -T core sh -c "
	if [ -n \"\$CORE_ADMIN_TOKEN\" ]; then printf yes; else printf no; fi
")
if [[ "$admin_configured" == "yes" ]]; then
	unauth_code="$(core_post_unauth_status /api/canonical-symbols/refresh '{}')"
	[[ "$unauth_code" == "403" ]] || fail "unauthenticated canonical refresh: expected 403, got $unauth_code"
	pass "unauthenticated canonical refresh rejected with 403"
else
	pass "admin token not configured; skipping 403 auth probe"
fi

refresh_body="$(core_post_admin /api/canonical-symbols/refresh '{}')"
printf '%s' "$refresh_body" | jq -e '
	(.symbols | type == "array") and
	(.symbols | length == 3) and
	([.symbols[].canonical] | sort == ["BTCUSD", "USTEC", "XAUUSD"]) and
	([.symbols[] | select(.resolved != true)] | length == 0)
' >/dev/null || fail "canonical refresh response did not resolve all canonical symbols"
pass "admin canonical refresh returned resolved XAUUSD/USTEC/BTCUSD mappings"

symbols_after="$(symbols_snapshot)"
[[ "$symbols_after" == "$symbols_before" ]] || fail "canonical symbol mapping/manual flags changed after refresh"
pass "canonical symbol mapping and manual flags unchanged after refresh"

broker_after="$(core_get /api/broker)"
printf '%s' "$broker_after" | jq -e '
	(.healthy == true) and
	([.warnings[]? | select(.code == "symbol_unresolved" or .severity == "error")] | length == 0)
' >/dev/null || fail "broker status unhealthy or unresolved warnings after refresh"
pass "broker status healthy without unresolved/error warnings after refresh"

[[ "$(state_snapshot)" == "$state_before" ]] || fail "/api/state changed after refresh"
pass "refresh did not mutate /api/state execution state"

[[ "$(positions_snapshot)" == "$positions_before" ]] || fail "/api/positions changed after refresh"
pass "refresh did not mutate positions"

[[ "$(trades_snapshot)" == "$trades_before" ]] || fail "/api/trades changed after refresh"
[[ "$(pnl_snapshot)" == "$pnl_before" ]] || fail "/api/pnl changed after refresh"
pass "refresh did not mutate trades or PnL"

[[ "$(trade_db_snapshot)" == "$db_before" ]] || fail "intents/positions/trades/fills rows changed after refresh"
pass "refresh did not mutate intents/positions/trades/fills row counts"

[[ "$(broker_settings_snapshot)" == "$settings_before" ]] || fail "broker_settings changed after refresh"
pass "refresh did not mutate broker settings (trading mode/timezone)"

printf 'ok  canonical refresh E2E left execution trade state untouched\n'
