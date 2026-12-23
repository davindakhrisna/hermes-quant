#!/usr/bin/env bash
# Short or long soak: probe the stack and snapshot trading state on an interval.
# Usage: scripts/test/soak.sh [minutes]   (SOAK_INTERVAL seconds, default 300)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

MINUTES="${1:-60}"
INTERVAL="${SOAK_INTERVAL:-300}"
ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "soak: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")
LOG_DIR="${SOAK_DIR:-backups}"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/soak-$(date -u +%Y%m%dT%H%M%SZ).log"

duration=$(awk -v m="$MINUTES" 'BEGIN { printf "%d", m * 60 }')
deadline=$(($(date +%s) + duration))
samples=0
failures=0
max_age=0

while (($(date +%s) < deadline)); do
	samples=$((samples + 1))
	now=$(date -u +%FT%TZ)

	if bash scripts/ops/health.sh >/dev/null 2>&1; then
		status=ok
	else
		status=fail
		failures=$((failures + 1))
		bash scripts/ops/health.sh >>"$LOG" 2>&1 || true
	fi

	metrics=$(timeout 15 "${DC[@]}" exec -T core curl -sS --max-time 5 http://127.0.0.1:8080/api/metrics 2>/dev/null || echo '{}')
	equity=$(echo "$metrics" | jq -r '.equity // "?"')
	trades=$(echo "$metrics" | jq -r '.trades_24h // "?"')
	open=$(echo "$metrics" | jq -r '.open_positions // "?"')
	halted=$(echo "$metrics" | jq -r 'if has("halted") then .halted else "?" end')
	last_bar=$(echo "$metrics" | jq -r '.last_bar_at // empty')
	age=unknown
	if [[ -n "$last_bar" ]]; then
		age=$(($(date -u +%s) - $(date -u -d "$last_bar" +%s)))
		((age > max_age)) && max_age=$age
	fi

	printf '%s status=%s equity=%s trades24h=%s open=%s halted=%s bar_age=%s\n' \
		"$now" "$status" "$equity" "$trades" "$open" "$halted" "$age" >>"$LOG"
	sleep "$INTERVAL"
done

printf 'soak: %d samples, %d failures, max bar age %ss, log %s\n' "$samples" "$failures" "$max_age" "$LOG"
((failures == 0))
