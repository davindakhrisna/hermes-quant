#!/usr/bin/env bash
# Run a throwaway core against a scratch database and time the read endpoints
# that the dashboard and the agent use. The live stack is not touched.
# Usage: scripts/test/loadtest-api.sh [trades]   (default 50000)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

N="${1:-50000}"
ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "loadtest-api: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")
DB="loadtest"
PORT="18080"
NAME="loadtest-core"

psql_admin() {
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d postgres -c \"\$1\"" sh "$1"
}
psql_db() {
	local db="$1" sql="$2"
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\" -tAc \"\$2\"" sh "$db" "$sql"
}

USER=$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_USER\"")
PASS=$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_PASSWORD\"")
[[ -n "$USER" && -n "$PASS" ]] || {
	echo "loadtest-api: cannot resolve postgres credentials from the postgres container" >&2
	exit 1
}
ENC_USER=$(jq -rn --arg v "$USER" '$v|@uri')
ENC_PASS=$(jq -rn --arg v "$PASS" '$v|@uri')
CORE_IMAGE=$("${DC[@]}" config --format json | jq -r '.services.core.image')
[[ -n "$CORE_IMAGE" ]] || {
	echo "loadtest-api: cannot resolve core image" >&2
	exit 1
}
PG_CTR=$("${DC[@]}" ps -q postgres)
[[ -n "$PG_CTR" ]] || {
	echo "loadtest-api: postgres container is not running" >&2
	exit 1
}
NET=$(docker inspect "$PG_CTR" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
[[ -n "$NET" ]] || {
	echo "loadtest-api: cannot resolve postgres network" >&2
	exit 1
}
EGRESS_NET=$("${DC[@]}" config --format json | jq -r '.networks.egress.name // empty')
[[ -n "$EGRESS_NET" ]] || {
	echo "loadtest-api: cannot resolve egress network" >&2
	exit 1
}

cleanup() {
	docker rm -f "$NAME" >/dev/null 2>&1 || true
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

"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$DB" >/dev/null <<SQL
INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price,
                    pnl, r_multiple, exit_reason, opened_at, closed_at)
SELECT 1, 'load-' || g, 'BTCUSDm', 'buy', 0.01, 100, 100,
       round((random() * 4 - 2)::numeric, 2), round((random() * 4 - 2)::numeric, 4),
       'sl/tp', now() - (g % 400) * interval '1 hour', now() - (g % 400) * interval '1 hour'
FROM generate_series(1, $N) AS g;
SQL

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker create --name "$NAME" --network "$EGRESS_NET" -p "127.0.0.1:$PORT:8080" \
	-e "DATABASE_URL=postgres://$ENC_USER:$ENC_PASS@postgres:5432/$DB?sslmode=disable" \
	-e CORE_ADMIN_TOKEN=loadtest-admin-token \
	-e BROKER=fake -e ACCOUNT_EQUITY=10000 -e ACCOUNT_MODE=hedging -e KILL_DD_PCT=20 \
	"$CORE_IMAGE" >/dev/null
docker network connect "$NET" "$NAME"
docker start "$NAME" >/dev/null

for _ in $(seq 1 30); do
	curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
	sleep 1
done
curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null || {
	echo "loadtest-api: core did not come up" >&2
	exit 1
}

measure() {
	local label="$1" path="$2" max=0 total=0 times=5 t ms
	for _ in $(seq 1 "$times"); do
		t=$(curl -s -o /dev/null -w '%{time_total}' "http://127.0.0.1:$PORT$path")
		ms=$(awk -v t="$t" 'BEGIN { printf "%d", t * 1000 }')
		total=$((total + ms))
		((ms > max)) && max=$ms
	done
	printf 'loadtest-api: %-18s avg %4dms  max %4dms\n' "$label" $((total / times)) "$max"
	if ((max > 1000)); then
		echo "loadtest-api: $label too slow" >&2
		exit 1
	fi
}

measure "gate" "/api/gate"
measure "metrics" "/api/metrics"
measure "trades" "/api/trades?limit=10"
measure "rsi cycles" "/api/rsi/cycles"
echo "loadtest-api: ok ($N trades)"
