#!/usr/bin/env bash
# Stress the order path against a scratch database and the fake broker.
# Checks idempotency under parallel duplicates, throughput of sequential fills,
# and that a rejected concurrent burst does not deadlock.
# Usage: scripts/test/loadtest-orders.sh [orders]   (default 200)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

N="${1:-200}"
ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "loadtest-orders: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")
DB="loadtest_orders"
PORT="18081"
NAME="loadtest-orders"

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
	echo "loadtest-orders: cannot resolve postgres credentials from the postgres container" >&2
	exit 1
}
ENC_USER=$(jq -rn --arg v "$USER" '$v|@uri')
ENC_PASS=$(jq -rn --arg v "$PASS" '$v|@uri')
CORE_IMAGE=$("${DC[@]}" config --format json | jq -r '.services.core.image')
[[ -n "$CORE_IMAGE" ]] || {
	echo "loadtest-orders: cannot resolve core image" >&2
	exit 1
}
PG_CTR=$("${DC[@]}" ps -q postgres)
[[ -n "$PG_CTR" ]] || {
	echo "loadtest-orders: postgres container is not running" >&2
	exit 1
}
NET=$(docker inspect "$PG_CTR" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
[[ -n "$NET" ]] || {
	echo "loadtest-orders: cannot resolve postgres network" >&2
	exit 1
}
EGRESS_NET=$("${DC[@]}" config --format json | jq -r '.networks.egress.name // empty')
[[ -n "$EGRESS_NET" ]] || {
	echo "loadtest-orders: cannot resolve egress network" >&2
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
VALUES (1, 'orders', 'live', 'orders-hash', 'loadtest');
INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
  session_start_utc, session_end_utc, target_wr, target_rr, strategy_family)
VALUES (1, 'BTCUSD', 'BTCUSDm', 'M15', '00:00', '23:59', 55, 2, 'donchian-breakout');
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
	echo "loadtest-orders: core did not come up" >&2
	exit 1
}

curl -sf -X POST -H 'Content-Type: application/json' -H 'X-Admin-Token: loadtest-admin-token' -d '{"allow":true}' \
	"http://127.0.0.1:$PORT/api/settings/live" >/dev/null
curl -sf -X POST -H 'Content-Type: application/json' -d '{}' \
	"http://127.0.0.1:$PORT/api/accounts/sync" >/dev/null || true
# Raise the position cap in the scratch account so throughput is not limited by
# the one-position live rule; the live stack keeps max_positions = 1.
psql_db "$DB" "UPDATE account_guardrails SET max_positions = 1000 WHERE account_id = 1" >/dev/null

post() {
	local key="$1"
	curl -s -X POST -H 'Content-Type: application/json' \
		-d "{\"workspace_id\":1,\"idem_key\":\"$key\",\"symbol\":\"BTCUSDm\",\"side\":\"buy\",\"volume\":0.01,\"risk_pct\":0.25}" \
		"http://127.0.0.1:$PORT/api/intents"
}

# Parallel duplicates of one key must collapse into a single intent.
for i in $(seq 1 8); do post "dup-key" >/tmp/order-dup-"$i".json & done
wait
dups=$(psql_db "$DB" "SELECT count(*) FROM intents WHERE idem_key = 'dup-key'" | tr -d '[:space:]')
[[ "$dups" == "1" ]] || {
	echo "loadtest-orders: duplicate key created $dups intents" >&2
	exit 1
}
psql_db "$DB" "DELETE FROM positions" >/dev/null
echo "loadtest-orders: parallel duplicates collapsed to one intent"

start=$(date +%s%N)
filled=0
for i in $(seq 1 "$N"); do
	state=$(post "order-$i" | jq -r .state)
	[[ "$state" == "filled" ]] && filled=$((filled + 1))
done
elapsed_ms=$((($(date +%s%N) - start) / 1000000))
[[ "$filled" == "$N" ]] || {
	echo "loadtest-orders: $filled/$N filled" >&2
	exit 1
}
qps=$(awk -v n="$N" -v ms="$elapsed_ms" 'BEGIN { printf "%.1f", n / (ms / 1000) }')

unknown=$(psql_db "$DB" "SELECT count(*) FROM intents WHERE state NOT IN ('filled')" | tr -d '[:space:]')
[[ "$unknown" == "0" ]] || {
	echo "loadtest-orders: $unknown intents not filled" >&2
	exit 1
}

# A parallel burst must fill without deadlocks or lost intents.
burst=20
for i in $(seq 1 "$burst"); do post "burst-$i" >/tmp/order-burst-"$i".json & done
wait
burst_filled=$(psql_db "$DB" "SELECT count(*) FROM intents WHERE idem_key LIKE 'burst-%' AND state = 'filled'" | tr -d '[:space:]')
[[ "$burst_filled" == "$burst" ]] || {
	echo "loadtest-orders: burst filled $burst_filled/$burst" >&2
	exit 1
}

connections=$(psql_db "$DB" "SELECT count(*) FROM pg_stat_activity WHERE datname = '$DB'" | tr -d '[:space:]')
echo "loadtest-orders: $N/$N filled at ${qps} orders/s, burst $burst_filled/$burst, $connections connections, ok"
