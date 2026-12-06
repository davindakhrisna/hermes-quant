#!/usr/bin/env bash
# Operations probe: every container healthy, the control plane answering, the
# live feed fresh. Exits non-zero with a reason so a cron job or watchdog can
# act on it. Read-only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$([ -f .env ] && echo .env || echo .env.example)}"
DC=(docker compose --env-file "$ENV_FILE")
MAX_BAR_AGE="${MAX_BAR_AGE:-}"

fail() {
	printf 'unhealthy: %s\n' "$*" >&2
	exit 1
}

for name in $("${DC[@]}" ps --services); do
	id=$("${DC[@]}" ps -q "$name" 2>/dev/null || true)
	[[ -n "$id" ]] || fail "service $name is not running"
	state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")
	case "$state" in
	healthy | running) ;;
	*) fail "service $name is $state" ;;
	esac
done

metrics=$("${DC[@]}" exec -T core curl -sS --max-time 5 http://127.0.0.1:8080/api/metrics) || fail "core metrics unreachable"
echo "$metrics" | jq -e . >/dev/null || fail "core metrics are not JSON"

ws_json=$("${DC[@]}" exec -T core curl -sS --max-time 5 http://127.0.0.1:8080/api/workspace 2>/dev/null || echo '{}')
inst=$(echo "$ws_json" | jq -r '.instrument // "BTCUSD"' 2>/dev/null || echo "BTCUSD")
if [[ -z "$MAX_BAR_AGE" ]]; then
	tf=$(echo "$ws_json" | jq -r '.timeframe // "M15"' 2>/dev/null || echo "M15")
	case "$tf" in
	M1) MAX_BAR_AGE=600 ;;
	M5) MAX_BAR_AGE=900 ;;
	M15) MAX_BAR_AGE=2400 ;;
	M30) MAX_BAR_AGE=4200 ;;
	H1) MAX_BAR_AGE=8100 ;;
	H4) MAX_BAR_AGE=30000 ;;
	D1) MAX_BAR_AGE=180000 ;;
	*) MAX_BAR_AGE=2400 ;;
	esac
fi

last_bar=$(echo "$metrics" | jq -r '.last_bar_at // empty')
[[ -n "$last_bar" ]] || fail "no bars recorded"
age=$(($(date -u +%s) - $(date -u -d "$last_bar" +%s)))
dow=$(date -u +%u)
is_crypto=0
[[ "$inst" == "BTCUSD" || "$inst" == "ETHUSD" ]] && is_crypto=1
if ((is_crypto == 0 && (dow == 6 || dow == 7))); then
	bar_note="market closed (weekend, last bar ${age}s old)"
else
	((age <= MAX_BAR_AGE)) || fail "last bar is ${age}s old (limit ${MAX_BAR_AGE}s)"
	bar_note="last bar ${age}s old"
fi

connections=$(echo "$metrics" | jq -r '.db_connections // 0')
((connections <= 80)) || fail "database has ${connections} connections"

halted=$(echo "$metrics" | jq -r '.halted')
[[ "$halted" == "false" ]] || echo "warning: account is halted" >&2

echo "ok: $("${DC[@]}" ps --services | wc -l) services, metrics fresh, ${bar_note}"
