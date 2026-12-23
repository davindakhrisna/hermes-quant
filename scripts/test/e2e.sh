#!/usr/bin/env bash
# End-to-end: real MT5 execution on the demo account, workspace invariants,
# idempotency and the dashboard-controlled live switch. Resets the database.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# This suite truncates every table. Require an explicit opt-in so it can never
# wipe a database that holds workspaces the operator cares about.
if [[ "${E2E_CONFIRM:-}" != "yes" ]]; then
	echo "e2e: destructive (truncates the database); rerun with E2E_CONFIRM=yes" >&2
	exit 1
fi

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "e2e: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")
bridge_mode=$("${DC[@]}" exec -T bridge python -c "import json, urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8090/healthz', timeout=5)).get('trading_mode', 'NORMAL'))") || {
	echo "e2e: bridge healthz unreachable" >&2
	exit 1
}

E2E_DB="${E2E_DB:-$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_DB\"" 2>/dev/null || true)}"
[[ -n "$E2E_DB" ]] || {
	echo "e2e: cannot resolve POSTGRES_DB from the postgres container" >&2
	exit 1
}
E2E_CORE_MODE="${E2E_CORE_MODE:-compose}"
E2E_CORE_CTR="${E2E_CORE_CTR:-core}"
E2E_RUNNER_MODE="${E2E_RUNNER_MODE:-compose}"
if [[ -z "${E2E_RUNNER_IMAGE:-}" ]]; then
	E2E_RUNNER_IMAGE=$("${DC[@]}" config --format json | jq -r '.services.brain.image')
fi
[[ -n "$E2E_RUNNER_IMAGE" ]] || {
	echo "e2e: cannot resolve the brain image" >&2
	exit 1
}
E2E_CORE_INTERNAL="${E2E_CORE_INTERNAL:-http://core:8080}"
E2E_NET="${E2E_NET:-}"
if [[ "$E2E_CORE_MODE" == "docker" ]]; then
	ADMIN_TOKEN="${E2E_ADMIN_TOKEN:-$(docker exec "$E2E_CORE_CTR" sh -c "printf %s \"\$CORE_ADMIN_TOKEN\"" 2>/dev/null || true)}"
else
	ADMIN_TOKEN="${E2E_ADMIN_TOKEN:-$("${DC[@]}" exec -T core sh -c "printf %s \"\$CORE_ADMIN_TOKEN\"" 2>/dev/null || true)}"
fi

core_curl() {
	if [[ "$E2E_CORE_MODE" == "docker" ]]; then
		docker exec "$E2E_CORE_CTR" curl -sS -H "X-Admin-Token: $ADMIN_TOKEN" "$@"
	else
		"${DC[@]}" exec -T "$E2E_CORE_CTR" curl -sS -H "X-Admin-Token: $ADMIN_TOKEN" "$@"
	fi
}

run_py() {
	local code="$1"
	if [[ "$E2E_RUNNER_MODE" == "docker" ]]; then
		docker run --rm --network "$E2E_NET" -e CORE_URL="$E2E_CORE_INTERNAL" "$E2E_RUNNER_IMAGE" python -c "$code"
	else
		"${DC[@]}" exec -T brain python -c "$code"
	fi
}

pass() { printf 'pass  %s\n' "$*"; }
fail() {
	printf 'FAIL  %s\n' "$*" >&2
	exit 1
}

req() {
	local method="$1" path="$2" body="${3:-}"
	if [[ "$method" == "GET" ]]; then
		core_curl "http://127.0.0.1:8080$path"
	else
		core_curl -X "$method" -H "Content-Type: application/json" --data "$body" "http://127.0.0.1:8080$path"
	fi
}

status_of() {
	local method="$1" path="$2" body="${3:-}"
	if [[ "$method" == "GET" ]]; then
		core_curl -o /dev/null -w "%{http_code}" "http://127.0.0.1:8080$path"
	else
		core_curl -o /dev/null -w "%{http_code}" -X "$method" -H "Content-Type: application/json" --data "$body" "http://127.0.0.1:8080$path"
	fi
}

psql_t() {
	"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\" -tAc \"\$2\"" sh "$E2E_DB" "$1"
}

close_test_positions() {
	"${DC[@]}" exec -T bridge python - <<'PY'
from mt5linux import MetaTrader5
import bridge
client = bridge.connect()
try:
    for position in (client.positions_get() or []):
        if (position.comment or '').startswith('hermes-quant') or bridge.TRADING_MODE == 'HERETIC':
            payload = {'ticket': int(position.ticket)}
            if bridge.TRADING_MODE == 'HERETIC':
                bridge.close_payload_gui(client, payload)
            else:
                bridge.close_payload(client, payload)
finally:
    bridge.close_rpyc(client)
PY
}

open_positions=$(psql_t "SELECT count(*) FROM positions")
[[ "$open_positions" == "0" ]] || fail "e2e: account is not flat ($open_positions open positions); flatten before destructive run"
halted_state=$(psql_t "SELECT halted FROM accounts WHERE id = 1")
[[ "$halted_state" == "f" || "$halted_state" == "false" ]] || fail "e2e: account is halted; clear halt before destructive run"
echo "e2e: maintenance confirmation E2E_CONFIRM=yes; database $E2E_DB"

close_test_positions
psql_t "TRUNCATE notifications, copilot_signals, replay_trades, replay_tests, replay_cursors, paper_trades, paper_tracks, knowledge_cards, proposals, postmortems, trades, fills, positions, intents, workspace_configs, workspaces RESTART IDENTITY CASCADE" >/dev/null
psql_t "INSERT INTO bootstrap_markers (name) VALUES ('default-paper-slots') ON CONFLICT (name) DO NOTHING" >/dev/null
psql_t "UPDATE whatsapp_config SET chat_id = '', verified = false, verified_at = NULL; UPDATE account_guardrails SET execution_mode = 'auto'" >/dev/null
psql_t "UPDATE accounts SET day_pnl = 0, halted = false WHERE id = 1" >/dev/null
psql_t "INSERT INTO replay_cursors (symbol, timeframe, replay_cursor_ts, realtime_cursor_ts, active_replay_test_id, updated_at)
  VALUES
    ('BTCUSDm', 'M15', now() - interval '200 days', now(), NULL, now()),
    ('USTECm', 'M15', now() - interval '200 days', now(), NULL, now()),
    ('XAUUSDm', 'M15', now() - interval '200 days', now(), NULL, now())
  ON CONFLICT (symbol, timeframe) DO UPDATE
    SET replay_cursor_ts = EXCLUDED.replay_cursor_ts,
        realtime_cursor_ts = EXCLUDED.realtime_cursor_ts,
        active_replay_test_id = NULL,
        updated_at = now()" >/dev/null
pass 'database reset'

metrics=$(req GET /api/metrics)
jq -e '.migrations_applied >= 7 and .equity > 0 and .halted == false' <<<"$metrics" >/dev/null || fail "metrics wrong: $metrics"
pass 'metrics endpoint reports schema and account state'

req POST /api/settings/live '{"allow":true}' >/dev/null
pass 'live trading enabled from the dashboard endpoint'

# A news halt and a manual halt are separate owners: the news service must not
# be able to clear a manual kill switch.
req POST /api/halt '{"reason":"manual test","source":"api"}' >/dev/null
[[ "$(status_of POST /api/resume '{"source":"news"}')" == "409" ]] || fail 'news resume cleared a manual halt'
pass 'news cannot clear a manual halt'
req POST /api/resume '{}' >/dev/null
[[ "$(jq -r .halted <<<"$(req GET /api/state)")" == "false" ]] || fail 'manual resume did not clear the halt'
pass 'manual resume clears the halt'

# Weekly breaker: force the week baseline high, run one sync, expect a halt
# that a manual resume can clear afterwards.
equity=$(req GET /api/state | jq -r .equity)
psql_t "UPDATE accounts SET week_start_equity = $equity * 2, week_start_at = now() WHERE id = 1" >/dev/null
req POST /api/accounts/sync >/dev/null
[[ "$(jq -r .halted <<<"$(req GET /api/state)")" == "true" ]] || fail 'weekly drawdown did not halt'
pass 'weekly breaker halts'
psql_t "UPDATE accounts SET week_start_equity = $equity, week_start_at = now() WHERE id = 1" >/dev/null
req POST /api/resume '{}' >/dev/null
req POST /api/accounts/sync >/dev/null
[[ "$(jq -r .halted <<<"$(req GET /api/state)")" == "false" ]] || fail 'resume after weekly halt failed'
pass 'weekly halt resumed'

cfg_a='{"instrument":"BTCUSD","broker_symbol":"BTCUSDm","timeframe":"M15","session_start_utc":"00:00","session_end_utc":"23:59","target_wr":55,"target_rr":2,"daily_dd_pct":5,"strategy_family":"donchian-breakout"}'
body_a=$(printf '{"name":"A","created_by":"operator","config":%s}' "$cfg_a")
resp=$(req POST /api/workspaces "$body_a")
id_a=$(jq -er .id <<<"$resp")
pass "workspace A created (id=$id_a)"

[[ "$(status_of POST /api/workspaces "$body_a")" == "409" ]] || fail 'duplicate config must be rejected'
pass 'duplicate config rejected'

cfg_b=$(jq -c '.instrument = "USTEC" | .broker_symbol = "USTECm"' <<<"$cfg_a")
body_b=$(printf '{"name":"B","created_by":"operator","config":%s}' "$cfg_b")
resp=$(req POST /api/workspaces "$body_b")
id_b=$(jq -er .id <<<"$resp")
pass "workspace B created (id=$id_b)"

[[ "$(status_of POST "/api/workspaces/$id_a/activate")" == "409" ]] || fail 'activation passed without a proven sample'
pass 'activation is gated by the 200-trade gate'

psql_t "INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason)
  SELECT $id_a, 'seed-a-' || g, 'BTCUSDm', 'buy', 0.01, 100, 100,
         CASE WHEN g % 3 = 0 THEN -1 ELSE 1.5 END,
         CASE WHEN g % 3 = 0 THEN -1 ELSE 1.5 END,
         'sl/tp'
  FROM generate_series(1, 210) AS g" >/dev/null
[[ "$(status_of POST "/api/workspaces/$id_a/activate")" == "200" ]] || fail 'activation failed after gate pass'
psql_t "DELETE FROM trades WHERE ticket LIKE 'seed-a-%'" >/dev/null
pass 'workspace A is the single live workspace'

if psql_t "UPDATE workspace_configs SET target_wr = 60 WHERE workspace_id = $id_a" >/dev/null 2>&1; then
	fail 'workspace config was updated in place'
fi
pass 'workspace config is immutable in the database'

# Proposal lifecycle: quarantine -> human promote -> draft workspace. A live
# workspace is never mutated and the new workspace is not activated here.
prop_cfg=$(printf '{"instrument":"BTCUSD","broker_symbol":"BTCUSDm","timeframe":"M15","session_start_utc":"00:00","session_end_utc":"23:59","target_wr":55,"target_rr":2,"strategy_family":"donchian-breakout","params":{"lookback":30}}')
prop=$(printf '{"workspace_id":%s,"config":%s,"metrics":{"expectancy_r":0.22,"n":180}}' "$id_a" "$prop_cfg")
resp=$(req POST /api/proposals "$prop")
prop_id=$(jq -er .id <<<"$resp")
[[ "$(jq -r .status <<<"$resp")" == "quarantined" ]] || fail "proposal not quarantined: $resp"
[[ "$(jq -r .status <<<"$(req POST /api/proposals "$prop")")" == "exists" ]] || fail 'duplicate proposal accepted'
pass "proposal quarantined (id=$prop_id)"

[[ "$(req GET /api/proposals | jq -r '.proposals | length')" == "1" ]] || fail 'proposal list is wrong'
promoted=$(req POST "/api/proposals/$prop_id/promote")
[[ "$(status_of POST "/api/proposals/$prop_id/promote")" == "410" ]] || fail 'legacy proposal promotion must be disabled'
[[ "$(req GET /api/state | jq -r .live_workspace_id)" == "$id_a" ]] || fail 'disabled promotion changed the live workspace'
pass 'legacy proposal promotion disabled; candidates must pass forward-test pipeline'

prop2="${prop//\"lookback\":30/\"lookback\":40}"
prop2_id=$(req POST /api/proposals "$prop2" | jq -er .id)
req POST "/api/proposals/$prop2_id/reject" >/dev/null
[[ "$(status_of POST "/api/proposals/$prop2_id/promote")" == "410" ]] || fail 'rejected proposal promotion must be disabled'
pass 'rejected proposal cannot be promoted'

del_body=$(printf '{"name":"delete-test","created_by":"operator","config":{"instrument":"XAUUSD","broker_symbol":"XAUUSDm","timeframe":"M15","session_start_utc":"00:00","session_end_utc":"23:59","target_wr":55,"target_rr":2,"strategy_family":"donchian-breakout"}}')
del_id=$(req POST /api/workspaces "$del_body" | jq -er .id)
[[ "$(status_of DELETE "/api/workspaces/$del_id")" == "200" ]] || fail 'draft delete failed'
[[ "$(psql_t "SELECT count(*) FROM workspaces WHERE id = $del_id")" == "0" ]] || fail 'draft still exists'
pass 'draft workspace can be deleted'
[[ "$(status_of DELETE "/api/workspaces/$id_a")" == "409" ]] || fail 'live workspace was deleted'
pass 'live workspace cannot be deleted'

# Per-workspace daily drawdown: a 6% day loss must reject orders on a workspace
# capped at 5%, even though the account ceiling is 20%.
equity=$(req GET /api/state | jq -r .equity)
ask=$(req GET '/api/price?name=BTCUSDm' | jq -r .ask)
psql_t "UPDATE accounts SET day_pnl = -($equity * 0.06) WHERE id = 1" >/dev/null
sl=$(jq -n --argjson a "$ask" '$a * 0.99')
dd_body=$(printf '{"workspace_id":%s,"idem_key":"e2e-dd","symbol":"BTCUSDm","side":"buy","volume":0.01,"risk_pct":0.25,"sl":%s}' "$id_a" "$sl")
dd_resp=$(req POST /api/intents "$dd_body")
[[ "$(jq -r .state <<<"$dd_resp")" == "rejected" ]] || fail "daily DD order was not rejected: $dd_resp"
[[ "$(jq -r .reason <<<"$dd_resp")" == *"daily-dd"* ]] || fail "wrong daily DD reason: $dd_resp"
psql_t "UPDATE accounts SET day_pnl = 0 WHERE id = 1" >/dev/null
pass 'per-workspace daily DD rejects the order'

dd_high='{"instrument":"BTCUSD","broker_symbol":"BTCUSDm","timeframe":"M15","session_start_utc":"00:00","session_end_utc":"23:59","target_wr":55,"target_rr":2,"daily_dd_pct":50,"strategy_family":"donchian-breakout"}'
dd_body=$(printf '{"name":"dd-high","created_by":"operator","config":%s}' "$dd_high")
[[ "$(status_of POST /api/workspaces "$dd_body")" == "400" ]] || fail 'workspace above the account DD ceiling was accepted'
pass 'daily DD above the account ceiling is rejected'

family_bad=$(printf '{"name":"family-bad","created_by":"operator","config":{"instrument":"BTCUSD","broker_symbol":"BTCUSDm","timeframe":"M15","session_start_utc":"00:00","session_end_utc":"23:59","target_wr":55,"target_rr":2,"strategy_family":"magic"}}')
[[ "$(status_of POST /api/workspaces "$family_bad")" == "400" ]] || fail 'unknown strategy family was accepted'
pass 'unknown strategy family is rejected'

no_sl=$(printf '{"workspace_id":%s,"idem_key":"e2e-nosl","symbol":"BTCUSDm","side":"buy","volume":0.01,"risk_pct":0.25}' "$id_a")
[[ "$(status_of POST /api/intents "$no_sl")" == "400" ]] || fail 'order without a stop was accepted'
pass 'order without a stop is rejected'

req POST /api/settings/live '{"allow":false}' >/dev/null
live_off=$(printf '{"workspace_id":%s,"idem_key":"e2e-live-off","symbol":"BTCUSDm","side":"buy","volume":0.01,"risk_pct":0.25,"sl":100}' "$id_a")
[[ "$(status_of POST /api/intents "$live_off")" == "422" ]] || fail 'order was accepted while live trading was off'
req POST /api/settings/live '{"allow":true}' >/dev/null
pass 'order is rejected while live trading is off'

price=$(req GET "/api/price?name=BTCUSDm" | jq -er .ask)
sl=$(jq -n "$price - 50")
tp=$(jq -n "$price + 100")
intent=$(printf '{"workspace_id":%s,"idem_key":"e2e-1","symbol":"BTCUSDm","side":"buy","volume":1.0,"risk_pct":0.25,"sl":%s,"tp":%s}' "$id_a" "$sl" "$tp")
order_started=$(date +%s%3N)
resp=$(req POST /api/intents "$intent")
order_ms=$(($(date +%s%3N) - order_started))
jq -e '.state == "filled"' <<<"$resp" >/dev/null || fail "intent was not filled: $resp"
intent_id=$(jq -er .intent_id <<<"$resp")
ticket=$(jq -er .ticket <<<"$resp")
[[ "$ticket" != "DRY-"* ]] || fail 'fill must come from the broker, not a simulation'
pass "order executed on MT5 (ticket=$ticket, ${order_ms}ms)"
provenance=$(
	"${DC[@]}" exec -T bridge python - "$ticket" <<'PY'
import sys
import bridge

client = bridge.connect()
try:
    for position in client.positions_get() or []:
        if int(position.ticket) == int(sys.argv[1]):
            print(f"{int(getattr(position, 'magic', 0) or 0)}|{getattr(position, 'comment', '') or ''}")
            break
finally:
    bridge.close_rpyc(client)
PY
)
order_magic="${provenance%%|*}"
order_comment="${provenance#*|}"
if [[ "$bridge_mode" == "HERETIC" ]]; then
	[[ "$order_magic" == "0" ]] || fail "HERETIC position magic is $order_magic"
	[[ "$order_comment" != hermes-quant* ]] || fail "HERETIC position carried bot comment: $order_comment"
	pass "HERETIC order recorded as manual (magic=$order_magic, comment='$order_comment')"
else
	[[ "$order_comment" == hermes-quant* ]] || fail "NORMAL order missing bridge comment: $order_comment"
	pass "NORMAL order used API transport (comment='$order_comment')"
fi
[[ "$(psql_t "SELECT sl FROM positions WHERE ticket = '$ticket'")" != "0.00000" ]] || fail 'stop loss was not stored'
pass 'stop loss stored on the position'
stored_volume=$(psql_t "SELECT volume FROM positions WHERE ticket = '$ticket'")
awk -v v="$stored_volume" 'BEGIN{exit !(v < 1)}' || fail "server accepted the caller volume: $stored_volume"
pass "server sized the order to $stored_volume lots"

bid=$(req GET "/api/price?name=BTCUSDm" | jq -er .bid)
new_sl=$(jq -n --argjson sl "$sl" --argjson bid "$bid" \
	'((($sl + 5) * 100 | round) / 100) as $cand | if $cand < $bid then $cand else $sl end')
mod_resp=$(req POST "/api/positions/$ticket/modify" "$(jq -n --argjson sl "$new_sl" '{sl:$sl}')")
jq -e --argjson sl "$new_sl" '.sl == $sl' <<<"$mod_resp" >/dev/null || fail "modify failed: $mod_resp"
stored_sl=$(psql_t "SELECT sl FROM positions WHERE ticket = '$ticket'")
awk -v a="$stored_sl" -v b="$new_sl" 'BEGIN{d=a-b; if(d<0)d=-d; exit !(d<0.0001)}' || fail "modified stop loss not stored: $stored_sl != $new_sl"
pass "position stop loss modified to $new_sl"

resp2=$(req POST /api/intents "$intent")
[[ "$(jq -r .intent_id <<<"$resp2")" == "$intent_id" ]] || fail 'idempotent replay created a new intent'
pass 'replay returns the recorded intent'

intent_conflict=$(jq -c '.sl = (.sl - 25)' <<<"$intent")
[[ "$(status_of POST /api/intents "$intent_conflict")" == "409" ]] || fail 'conflicting payload must be rejected'
pass 'conflicting payload rejected'

[[ "$(psql_t "SELECT count(*) FROM positions WHERE workspace_id = $id_a")" == "1" ]] || fail 'expected one open position'
pass 'position recorded'

[[ "$(status_of POST "/api/workspaces/$id_b/activate")" == "409" ]] || fail 'activation with open positions must fail'
pass 'activation blocked while positions are open'

closed=$(req POST "/api/positions/$ticket/close" "")
jq -e '.pnl != null and .r_multiple != null' <<<"$closed" >/dev/null || fail "close did not record a trade: $closed"
pass "position closed and trade recorded (pnl=$(jq -r .pnl <<<"$closed"), R=$(jq -r .r_multiple <<<"$closed"))"
[[ "$(psql_t "SELECT count(*) FROM positions WHERE workspace_id = $id_a")" == "0" ]] || fail 'closed position still open in the ledger'
[[ "$(psql_t "SELECT count(*) FROM trades WHERE workspace_id = $id_a")" == "1" ]] || fail 'trade row missing'
[[ "$(req GET /api/pnl | jq -r .trades)" == "1" ]] || fail 'pnl summary did not pick up the trade'
pass 'ledger, positions and pnl agree'

[[ "$(status_of POST "/api/positions/$ticket/close" "")" == "404" ]] || fail 'closing twice was accepted'
[[ "$(psql_t "SELECT count(*) FROM trades WHERE ticket = '$ticket'")" == "1" ]] || fail 'close was recorded twice'
pass 'closing the same position twice is rejected'

recon=$(req GET /api/reconciliation)
jq -e '.matched >= 1 and (.missing_at_broker | length) == 0' <<<"$recon" >/dev/null || fail "reconciliation mismatch: $recon"
pass 'reconciliation matches the broker deal'

gate=$(req GET /api/gate)
jq -e '.pass == false and .progress == 1 and (.reasons | index("not enough trades"))' <<<"$gate" >/dev/null || fail "gate verdict wrong: $gate"
pass 'gate refuses an unproven sample'

reviewed=$(run_py 'import postmortem, core_client; print(postmortem.review(core_client))' | tail -1)
[[ "$reviewed" == "1" ]] || fail "postmortem pass recorded $reviewed rows"
pm=$(req GET /api/postmortems)
jq -e '.postmortems | length == 1' <<<"$pm" >/dev/null || fail "postmortem missing: $pm"
jq -e '.postmortems[0].category == "normal_variance"' <<<"$pm" >/dev/null || fail "unexpected category: $pm"
reviewed=$(run_py 'import postmortem, core_client; print(postmortem.review(core_client))' | tail -1)
[[ "$reviewed" == "0" ]] || fail 'postmortem pass is not idempotent'
pass 'postmortem recorded once per trade'

# Gate PASS path: seed 210 deterministic trades (2 wins per loss) and confirm
# the verdict flips to pass, then remove them so later steps see the real ledger.
psql_t "INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason)
  SELECT $id_a, 'sim-' || g, 'BTCUSDm', 'buy', 0.01, 100, 100,
         CASE WHEN g % 3 = 0 THEN -1 ELSE 1.5 END,
         CASE WHEN g % 3 = 0 THEN -1 ELSE 1.5 END,
         'sl/tp'
  FROM generate_series(1, 210) AS g" >/dev/null
proven=$(req GET /api/gate)
jq -e '.pass == true and .progress >= 210 and (.reasons | length) == 0' <<<"$proven" >/dev/null || fail "gate did not pass: $proven"
pass 'gate passes a proven sample of 210 trades'
psql_t "DELETE FROM trades WHERE ticket LIKE 'sim-%'" >/dev/null

# Generator: the same deterministic search the runner runs every 6h. The
# number of new quarantined rows must equal what it reports.
before=$(req GET '/api/proposals?status=quarantined' | jq '.proposals | length')
generated=$(run_py 'import core_client, propose; print(propose.generate(core_client, 2))' | tail -1)
after=$(req GET '/api/proposals?status=quarantined' | jq '.proposals | length')
[[ "$((after - before))" == "$generated" ]] || fail "generator reported $generated but added $((after - before))"
pass "generator quarantined $generated candidate(s)"
if [[ "$generated" != "0" ]]; then
	req GET '/api/proposals?status=quarantined' | jq -e '.proposals | any(.config.params | length > 0)' >/dev/null || fail 'proposal is missing strategy params'
	pass 'proposal carries strategy params'
fi

psql_t "INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason)
  SELECT $id_b, 'seed-b-' || g, 'USTECm', 'buy', 0.01, 100, 100,
         CASE WHEN g % 3 = 0 THEN -1 ELSE 1.5 END,
         CASE WHEN g % 3 = 0 THEN -1 ELSE 1.5 END,
         'sl/tp'
  FROM generate_series(1, 210) AS g" >/dev/null
[[ "$(status_of POST "/api/workspaces/$id_b/activate")" == "200" ]] || fail 'activation after flatten failed'
psql_t "DELETE FROM trades WHERE ticket LIKE 'seed-b-%'" >/dev/null
pass 'workspace B promoted after flatten'

# Exit detection: close the position at the broker only, bypassing core. The
# monitor must find the closing deal and write the trade with its R.
price_b=$(req GET "/api/price?name=USTECm" | jq -er .ask)
sl_b=$(jq -n "$price_b - 20")
tp_b=$(jq -n "$price_b + 40")
intent_b=$(printf '{"workspace_id":%s,"idem_key":"e2e-exit","symbol":"USTECm","side":"buy","volume":0.1,"risk_pct":0.25,"sl":%s,"tp":%s}' "$id_b" "$sl_b" "$tp_b")
resp=$(req POST /api/intents "$intent_b")
jq -e '.state == "filled"' <<<"$resp" >/dev/null || fail "second order was not filled: $resp"
ticket_b=$(jq -er .ticket <<<"$resp")
pass "second position opened (ticket=$ticket_b)"

"${DC[@]}" exec -T bridge python - "$ticket_b" <<'PY'
import sys
import bridge
ticket = int(sys.argv[1])
client = bridge.connect()
try:
    if bridge.TRADING_MODE == 'HERETIC':
        bridge.close_payload_gui(client, {'ticket': ticket})
    else:
        bridge.close_payload(client, {'ticket': ticket})
finally:
    bridge.close_rpyc(client)
PY

for _ in $(seq 1 12); do
	count=$(psql_t "SELECT count(*) FROM trades WHERE ticket = '$ticket_b'")
	[[ "$count" == "1" ]] && break
	sleep 3
done
[[ "$count" == "1" ]] || fail 'monitor did not record the broker-side exit'
[[ "$(psql_t "SELECT exit_reason FROM trades WHERE ticket = '$ticket_b'")" == "sl/tp" ]] || fail 'exit reason is not sl/tp'
pass 'monitor recorded the broker-side exit'

price_stale=$(req GET "/api/price?name=BTCUSDm" | jq -er .ask)
sl_stale=$(jq -n "$price_stale - 500")
tp_stale=$(jq -n "$price_stale + 1000")
stale=$(printf '{"workspace_id":%s,"idem_key":"e2e-2","symbol":"BTCUSDm","side":"buy","volume":1.0,"risk_pct":0.25,"sl":%s,"tp":%s}' "$id_a" "$sl_stale" "$tp_stale")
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

# Recursive self improvement: a win rate below target must promote a new draft
# workspace automatically, without any human approval.
live_id=$(psql_t "SELECT id FROM workspaces WHERE status = 'live'")
for _ in $(seq 1 25); do
	bar_count=$(psql_t "SELECT count(*) FROM bars WHERE symbol = 'USTECm' AND timeframe = 'M15'")
	[[ "$bar_count" -ge 100 ]] && break
	sleep 3
done
psql_t "INSERT INTO trades (workspace_id, ticket, symbol, side, volume, open_price, close_price, pnl, r_multiple, exit_reason)
  SELECT $live_id, 'rsi-sim-' || g, 'USTECm', 'buy', 0.01, 100, 100, -1, -1, 'sl/tp'
  FROM generate_series(1, 30) AS g" >/dev/null
# The isolated suite runs without the brain forward worker, so release the
# historical replay slot that the core lifecycle queued for USTECm.
psql_t "UPDATE replay_cursors SET active_replay_test_id = NULL WHERE symbol = 'USTECm' AND timeframe = 'M15'" >/dev/null
rsi_raw=$(run_py 'import core_client, rsi, urllib.error
try:
    print(rsi.run(core_client))
except urllib.error.HTTPError as exc:
    print("RSIERR", exc.code, exc.read().decode())
    print(0)' 2>&1)
promoted=$(tail -1 <<<"$rsi_raw")
[[ "$promoted" =~ ^[0-9]+$ ]] && [[ "$promoted" != "0" ]] || fail "rsi did not promote: $rsi_raw"
[[ "$(psql_t "SELECT created_by FROM workspaces WHERE id = $promoted")" == "rsi-agent" ]] || fail 'rsi workspace has the wrong author'
[[ "$(req GET /api/rsi/cycles | jq '.cycles | length')" -ge 1 ]] || fail 'rsi cycle was not recorded'
psql_t "DELETE FROM trades WHERE ticket LIKE 'rsi-sim-%'" >/dev/null
pass "rsi promoted workspace $promoted without approval"

pass 'phase 3 e2e complete'

bash scripts/ops/backup.sh >/dev/null
dump=$(find backups -maxdepth 1 -name 'hermes-quant-*.sql.gz' -printf '%T@ %p\n' | sort -nr | head -1 | cut -d' ' -f2-)
[[ -s "$dump" ]] || fail 'backup dump is empty'
pass "backup written ($dump)"

bash scripts/ops/restore.sh "$dump" e2e_restore >/dev/null
tables=$("${DC[@]}" exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d e2e_restore -tAc \"SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'\"" | tr -d '[:space:]')
[[ "$tables" -ge 14 ]] || fail "restore produced only $tables tables"
"${DC[@]}" exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d postgres -c \"DROP DATABASE e2e_restore\"" >/dev/null
pass "restore verified ($tables tables)"
