#!/usr/bin/env bash
# One-line operational summary. Prints it, and also sends it through the
# optional ALERT_WEBHOOK_URL so a cron job can deliver it anywhere.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "daily-summary: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
BACKUP_DIR="${BACKUP_DIR:-$(env_value BACKUP_DIR)}"
BACKUP_DIR="${BACKUP_DIR:-backups}"
TIMEOUT="${SUMMARY_TIMEOUT:-$(env_value SUMMARY_TIMEOUT)}"
TIMEOUT="${TIMEOUT:-15}"

metrics=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 http://127.0.0.1:8080/api/metrics) ||
	{
		echo "daily-summary: core metrics unreachable" >&2
		exit 1
	}
gate=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 http://127.0.0.1:8080/api/gate) ||
	{
		echo "daily-summary: core gate unreachable" >&2
		exit 1
	}
cycles_json=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 http://127.0.0.1:8080/api/rsi/cycles) ||
	{
		echo "daily-summary: rsi cycles unreachable" >&2
		exit 1
	}
cycles=$(jq '.cycles | length' <<<"$cycles_json")

latest=$(find "$BACKUP_DIR" -maxdepth 1 -name 'hermes-quant-*.sql.gz' -printf '%T@\n' 2>/dev/null | sort -nr | head -1 | cut -d. -f1 || true)
latest="${latest:-0}"
backup_age=$((latest > 0 ? ($(date -u +%s) - latest) / 3600 : -1))

line=$(jq -r --argjson gate "$gate" --argjson cycles "$cycles" --argjson backup_age "$backup_age" \
	'"hermes-quant: equity=\(.equity) day_pnl=\(.day_pnl) halted=\(.halted) open=\(.open_positions) trades24h=\(.trades_24h) gate=\($gate.progress)/\($gate.target) pass=\($gate.pass) cycles=\($cycles) backup_age_h=\($backup_age) bar_age_ok=\(.last_bar_at != null)"' <<<"$metrics")

echo "$line"
if ! bash scripts/ops/alert.sh "$line" info; then
	echo "daily-summary: alert delivery failed" >&2
	exit 1
fi
