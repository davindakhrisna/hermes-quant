#!/usr/bin/env bash
# Stress the order path against a scratch database and the fake broker.
# Checks idempotency under parallel duplicates, throughput of sequential fills,
# and that a rejected concurrent burst does not deadlock.
# Usage: scripts/test/loadtest-orders.sh [orders]   (default 200)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

N="${1:-200}"
ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")
USER="${POSTGRES_USER:-$(sed -n 's/^POSTGRES_USER=//p' "$ENV_FILE" | head -1)}"
USER="${USER:-cloudquant}"
PASS="${POSTGRES_PASSWORD:-$(sed -n 's/^POSTGRES_PASSWORD=//p' "$ENV_FILE" | head -1)}"
DB="loadtest_orders"
PORT="18081"
NAME="loadtest-orders"
NET=$(docker inspect hermes-quant-postgres-1 --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')

cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  "${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null 2>&1 || true
}
trap cleanup EXIT

"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null
"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "CREATE DATABASE $DB" >/dev/null
"${DC[@]}" exec -T postgres bash -c "pg_dump -U $USER -d ${POSTGRES_DB:-cloudquant} --schema-only" | \
  "${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" >/dev/null

"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" >/dev/null <<'SQL'
INSERT INTO workspaces (id, name, status, config_hash, created_by)
VALUES (1, 'orders', 'live', 'orders-hash', 'loadtest');
INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
  session_start_utc, session_end_utc, target_wr, target_rr, strategy_family)
VALUES (1, 'BTCUSD', 'BTCUSDm', 'M15', '00:00', '23:59', 55, 2, 'donchian-breakout');
SQL

docker run -d --rm --name "$NAME" --network "$NET" -p "127.0.0.1:$PORT:8080" \
  -e "DATABASE_URL=postgres://$USER:$PASS@postgres:5432/$DB?sslmode=disable" \
  -e BROKER=fake -e ACCOUNT_EQUITY=10000 -e ACCOUNT_MODE=hedging -e KILL_DD_PCT=20 \
  hermes-quant-core >/dev/null
for _ in $(seq 1 30); do
  curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
  sleep 1
done

curl -sf -X POST -H 'Content-Type: application/json' -d '{"allow":true}' \
  "http://127.0.0.1:$PORT/api/settings/live" >/dev/null
curl -sf -X POST -H 'Content-Type: application/json' -d '{}' \
  "http://127.0.0.1:$PORT/api/accounts/sync" >/dev/null || true
# Raise the position cap in the scratch account so throughput is not limited by
# the one-position live rule; the live stack keeps max_positions = 1.
"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -c \
  "UPDATE account_guardrails SET max_positions = 1000 WHERE account_id = 1" >/dev/null

post() {
  local key="$1"
  curl -s -X POST -H 'Content-Type: application/json' \
    -d "{\"workspace_id\":1,\"idem_key\":\"$key\",\"symbol\":\"BTCUSDm\",\"side\":\"buy\",\"volume\":0.01,\"risk_pct\":0.25}" \
    "http://127.0.0.1:$PORT/api/intents"
}

# Parallel duplicates of one key must collapse into a single intent.
for i in $(seq 1 8); do post "dup-key" >/tmp/order-dup-"$i".json & done
wait
dups=$("${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -tAc \
  "SELECT count(*) FROM intents WHERE idem_key = 'dup-key'")
[[ "$dups" == "1" ]] || { echo "loadtest-orders: duplicate key created $dups intents" >&2; exit 1; }
"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -c "DELETE FROM positions" >/dev/null
echo "loadtest-orders: parallel duplicates collapsed to one intent"

start=$(date +%s%N)
filled=0
for i in $(seq 1 "$N"); do
  state=$(post "order-$i" | jq -r .state)
  [[ "$state" == "filled" ]] && filled=$((filled + 1))
done
elapsed_ms=$(( ($(date +%s%N) - start) / 1000000 ))
[[ "$filled" == "$N" ]] || { echo "loadtest-orders: $filled/$N filled" >&2; exit 1; }
qps=$(awk -v n="$N" -v ms="$elapsed_ms" 'BEGIN { printf "%.1f", n / (ms / 1000) }')

unknown=$("${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -tAc \
  "SELECT count(*) FROM intents WHERE state NOT IN ('filled')")
[[ "$unknown" == "0" ]] || { echo "loadtest-orders: $unknown intents not filled" >&2; exit 1; }

# A parallel burst must fill without deadlocks or lost intents.
burst=20
for i in $(seq 1 "$burst"); do post "burst-$i" >/tmp/order-burst-"$i".json & done
wait
burst_filled=$("${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -tAc \
  "SELECT count(*) FROM intents WHERE idem_key LIKE 'burst-%' AND state = 'filled'")
[[ "$burst_filled" == "$burst" ]] || { echo "loadtest-orders: burst filled $burst_filled/$burst" >&2; exit 1; }

connections=$("${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -tAc \
  "SELECT count(*) FROM pg_stat_activity WHERE datname = '$DB'")
echo "loadtest-orders: $N/$N filled at ${qps} orders/s, burst $burst_filled/$burst, $connections connections, ok"