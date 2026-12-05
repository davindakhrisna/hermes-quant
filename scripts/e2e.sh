#!/usr/bin/env bash
# End-to-end: real MT5 execution on the demo account, workspace invariants,
# idempotency and the dashboard-controlled live switch. Resets the database.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")

pass() { printf 'pass  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*" >&2; exit 1; }

req() {
  local method="$1" path="$2" body="${3:-}"
  if [[ "$method" == "GET" ]]; then
    "${DC[@]}" exec -T core curl -sS "http://127.0.0.1:8080$path"
  else
    "${DC[@]}" exec -T core curl -sS -X "$method" -H "Content-Type: application/json" --data "$body" "http://127.0.0.1:8080$path"
  fi
}

status_of() {
  local method="$1" path="$2" body="${3:-}"
  if [[ "$method" == "GET" ]]; then
    "${DC[@]}" exec -T core curl -sS -o /dev/null -w "%{http_code}" "http://127.0.0.1:8080$path"
  else
    "${DC[@]}" exec -T core curl -sS -o /dev/null -w "%{http_code}" -X "$method" -H "Content-Type: application/json" --data "$body" "http://127.0.0.1:8080$path"
  fi
}

psql_t() {
  "${DC[@]}" exec -T postgres psql -U "${POSTGRES_USER:-cloudquant}" -d "${POSTGRES_DB:-cloudquant}" -tAc "$1"
}

close_test_positions() {
  "${DC[@]}" exec -T bridge python - <<'PY'
from mt5linux import MetaTrader5
client = MetaTrader5(host='mt5', port=8001)
client.initialize()
for position in (client.positions_get() or []):
    if (position.comment or '').startswith('hermes-quant'):
        client.order_send({
            'action': 1, 'position': position.ticket, 'symbol': position.symbol,
            'volume': position.volume, 'type': 1 if int(position.type) == 0 else 0,
        })
client.shutdown()
PY
}

close_test_positions
psql_t "TRUNCATE fills, positions, intents, workspace_configs, workspaces RESTART IDENTITY CASCADE" >/dev/null
psql_t "UPDATE accounts SET day_pnl = 0, halted = false WHERE id = 1" >/dev/null
pass 'database reset'

req POST /api/settings/live '{"allow":true}' >/dev/null
pass 'live trading enabled from the dashboard endpoint'

cfg_a='{"instrument":"BTCUSD","broker_symbol":"BTCUSDm","timeframe":"M15","session_start_utc":"00:00","session_end_utc":"23:59","target_wr":55,"target_rr":2,"strategy_family":"donchian-breakout"}'
body_a=$(printf '{"name":"A","created_by":"operator","config":%s}' "$cfg_a")
resp=$(req POST /api/workspaces "$body_a")
id_a=$(jq -er .id <<< "$resp")
pass "workspace A created (id=$id_a)"

[[ "$(status_of POST /api/workspaces "$body_a")" == "409" ]] || fail 'duplicate config must be rejected'
pass 'duplicate config rejected'

cfg_b=$(sed 's/"BTCUSDm"/"BTCJPYm"/' <<< "$cfg_a")
body_b=$(printf '{"name":"B","created_by":"operator","config":%s}' "$cfg_b")
resp=$(req POST /api/workspaces "$body_b")
id_b=$(jq -er .id <<< "$resp")
pass "workspace B created (id=$id_b)"

[[ "$(status_of POST "/api/workspaces/$id_a/activate")" == "200" ]] || fail 'activation failed'
pass 'workspace A is the single live workspace'

intent=$(printf '{"workspace_id":%s,"idem_key":"e2e-1","symbol":"BTCUSDm","side":"buy","volume":0.01,"risk_pct":0.25}' "$id_a")
resp=$(req POST /api/intents "$intent")
jq -e '.state == "filled"' <<< "$resp" >/dev/null || fail "intent was not filled: $resp"
intent_id=$(jq -er .intent_id <<< "$resp")
ticket=$(jq -er .ticket <<< "$resp")
[[ "$ticket" != "DRY-"* ]] || fail 'fill must come from the broker, not a simulation'
pass "order executed on MT5 (ticket=$ticket)"

resp2=$(req POST /api/intents "$intent")
[[ "$(jq -r .intent_id <<< "$resp2")" == "$intent_id" ]] || fail 'idempotent replay created a new intent'
pass 'replay returns the recorded intent'

intent_conflict=$(sed 's/"volume":0.01/"volume":0.02/' <<< "$intent")
[[ "$(status_of POST /api/intents "$intent_conflict")" == "409" ]] || fail 'conflicting payload must be rejected'
pass 'conflicting payload rejected'

[[ "$(psql_t "SELECT count(*) FROM positions WHERE workspace_id = $id_a")" == "1" ]] || fail 'expected one open position'
pass 'position recorded'

[[ "$(status_of POST "/api/workspaces/$id_b/activate")" == "409" ]] || fail 'activation with open positions must fail'
pass 'activation blocked while positions are open'

psql_t "DELETE FROM positions WHERE workspace_id = $id_a" >/dev/null
close_test_positions
[[ "$(status_of POST "/api/workspaces/$id_b/activate")" == "200" ]] || fail 'activation after flatten failed'
pass 'workspace B promoted after flatten'

stale=$(sed 's/"e2e-1"/"e2e-2"/' <<< "$intent")
[[ "$(status_of POST /api/intents "$stale")" == "409" ]] || fail 'order from an archived workspace must be rejected'
pass 'archived workspace cannot place orders'

if psql_t "INSERT INTO workspaces (name, status, config_hash, created_by) VALUES ('evil', 'live', 'deadbeef', 'agent')" >/dev/null 2>&1; then
  fail 'database allowed a second live workspace'
fi
pass 'database rejects a second live workspace'

[[ "$(psql_t "SELECT count(*) FROM workspaces WHERE status = 'live'")" == "1" ]] || fail 'expected exactly one live workspace'
pass 'exactly one live workspace'

req POST /api/settings/live '{"allow":false}' >/dev/null
close_test_positions
pass 'live trading disabled again'

pass 'phase 3 e2e complete'
