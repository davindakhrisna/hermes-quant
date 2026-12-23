#!/usr/bin/env bash
# Seed a scratch database with synthetic trades and time the operational
# queries. The live database is never touched.
# Usage: scripts/test/loadtest.sh [trades]   (default 50000)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

N="${1:-50000}"
ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "loadtest: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")
DB="loadtest"

psql_admin() {
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d postgres -c \"\$1\"" sh "$1"
}
psql_db() {
	local db="$1" sql="$2"
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\" -tAc \"\$2\"" sh "$db" "$sql"
}

cleanup() {
	psql_admin "DROP DATABASE IF EXISTS \"$DB\"" >/dev/null 2>&1 || true
}
trap cleanup EXIT

psql_admin "DROP DATABASE IF EXISTS \"$DB\"" >/dev/null
psql_admin "CREATE DATABASE \"$DB\"" >/dev/null
"${DC[@]}" exec -T postgres sh -c "pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" --schema-only" |
	"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$DB" >/dev/null

"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$DB" >/dev/null <<'SQL'
INSERT INTO workspaces (id, name, status, config_hash, created_by)
VALUES (1, 'loadtest', 'live', 'loadtest-hash', 'loadtest');
INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
  session_start_utc, session_end_utc, target_wr, target_rr, strategy_family)
VALUES (1, 'BTCUSD', 'BTCUSDm', 'M15', '00:00', '23:59', 55, 2, 'donchian-breakout');
SQL

start=$(date +%s)
"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$DB" >/dev/null <<SQL
INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price,
                    pnl, r_multiple, exit_reason, opened_at, closed_at)
SELECT 1, 'load-' || g, 'BTCUSDm', 'buy', 0.01, 100, 100,
       round((random() * 4 - 2)::numeric, 2), round((random() * 4 - 2)::numeric, 4),
       'sl/tp', now() - (g % 400) * interval '1 hour', now() - (g % 400) * interval '1 hour'
FROM generate_series(1, $N) AS g;
SQL
echo "loadtest: seeded $N trades in $(($(date +%s) - start))s"

run_query() {
	local label="$1" query="$2" ms
	ms=$(psql_db "$DB" "EXPLAIN (ANALYZE, TIMING OFF) $query" | grep -o 'Execution Time: [0-9.]*' | awk '{printf "%d", $3}')
	printf 'loadtest: %-28s %5sms\n' "$label" "${ms:-?}"
	if ((${ms:-99999} > 1000)); then
		echo "loadtest: $label is too slow" >&2
		exit 1
	fi
}

run_query "gate sample" \
	"SELECT t.r_multiple FROM trades t JOIN workspaces w ON w.id = t.workspace_id WHERE w.status = 'live' ORDER BY t.closed_at"
run_query "trades 24h" \
	"SELECT count(*) FROM trades WHERE closed_at > now() - interval '24 hours'"
run_query "recent trades" \
	"SELECT ticket, symbol, side, volume, pnl, r_multiple FROM trades ORDER BY closed_at DESC LIMIT 10"
run_query "rsi cycles" \
	"SELECT id FROM rsi_cycles ORDER BY id DESC LIMIT 50"

echo "loadtest: ok"
