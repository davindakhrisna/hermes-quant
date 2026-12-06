#!/usr/bin/env bash
# Run a throwaway core against a scratch database and time the read endpoints
# that the dashboard and the agent use. The live stack is not touched.
# Usage: scripts/test/loadtest-api.sh [trades]   (default 50000)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

N="${1:-50000}"
ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")
USER="${POSTGRES_USER:-$(sed -n 's/^POSTGRES_USER=//p' "$ENV_FILE" | head -1)}"
USER="${USER:-cloudquant}"
PASS="${POSTGRES_PASSWORD:-$(sed -n 's/^POSTGRES_PASSWORD=//p' "$ENV_FILE" | head -1)}"
[[ -n "$PASS" ]] || { echo "loadtest-api: POSTGRES_PASSWORD is required" >&2; exit 1; }
DB="loadtest"
PORT="18080"
NAME="loadtest-core"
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
VALUES (1, 'loadtest', 'live', 'loadtest-hash', 'loadtest');
INSERT INTO workspace_configs (workspace_id, instrument, broker_symbol, timeframe,
  session_start_utc, session_end_utc, target_wr, target_rr, strategy_family)
VALUES (1, 'BTCUSD', 'BTCUSDm', 'M15', '00:00', '23:59', 55, 2, 'donchian-breakout');
SQL

"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" >/dev/null <<SQL
INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price,
                    pnl, r_multiple, exit_reason, opened_at, closed_at)
SELECT 1, 'load-' || g, 'BTCUSDm', 'buy', 0.01, 100, 100,
       round((random() * 4 - 2)::numeric, 2), round((random() * 4 - 2)::numeric, 4),
       'sl/tp', now() - (g % 400) * interval '1 hour', now() - (g % 400) * interval '1 hour'
FROM generate_series(1, $N) AS g;
SQL

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --rm --name "$NAME" --network "$NET" -p "127.0.0.1:$PORT:8080" \
  -e "DATABASE_URL=postgres://$USER:$PASS@postgres:5432/$DB?sslmode=disable" \
  -e BROKER=fake -e ACCOUNT_EQUITY=10000 -e ACCOUNT_MODE=hedging -e KILL_DD_PCT=20 \
  hermes-quant-core >/dev/null

for _ in $(seq 1 30); do
  curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
  sleep 1
done
curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null || { echo "loadtest: core did not come up" >&2; exit 1; }

measure() {
  local label="$1" path="$2" max=0 total=0 times=5
  for _ in $(seq 1 "$times"); do
    t=$(curl -s -o /dev/null -w '%{time_total}' "http://127.0.0.1:$PORT$path")
    ms=$(awk -v t="$t" 'BEGIN { printf "%d", t * 1000 }')
    total=$((total + ms))
    (( ms > max )) && max=$ms
  done
  printf 'loadtest-api: %-18s avg %4dms  max %4dms\n' "$label" $((total / times)) "$max"
  if (( max > 1000 )); then echo "loadtest-api: $label too slow" >&2; exit 1; fi
}

measure "gate" "/api/gate"
measure "metrics" "/api/metrics"
measure "trades" "/api/trades?limit=10"
measure "rsi cycles" "/api/rsi/cycles"
echo "loadtest-api: ok ($N trades)"
