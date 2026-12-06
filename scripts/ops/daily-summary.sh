#!/usr/bin/env bash
# One-line operational summary. Prints it, and also sends it through the
# optional ALERT_WEBHOOK_URL so a cron job can deliver it anywhere.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$([ -f .env ] && echo .env || echo .env.example)}"
DC=(docker compose --env-file "$ENV_FILE")

metrics=$("${DC[@]}" exec -T core curl -sS --max-time 5 http://127.0.0.1:8080/api/metrics)
gate=$("${DC[@]}" exec -T core curl -sS --max-time 5 http://127.0.0.1:8080/api/gate)
cycles=$("${DC[@]}" exec -T core curl -sS --max-time 5 http://127.0.0.1:8080/api/rsi/cycles 2>/dev/null | jq '.cycles | length' 2>/dev/null || echo 0)

latest=$(find backups -maxdepth 1 -name 'hermes-quant-*.sql.gz' -printf '%T@\n' 2>/dev/null | sort -nr | head -1 | cut -d. -f1 || true)
latest="${latest:-0}"
backup_age=$((latest > 0 ? ($(date -u +%s) - latest) / 3600 : -1))

line=$(jq -r --argjson gate "$gate" --argjson cycles "$cycles" --argjson backup_age "$backup_age" \
	'"hermes-quant: equity=\(.equity) day_pnl=\(.day_pnl) halted=\(.halted) open=\(.open_positions) trades24h=\(.trades_24h) gate=\($gate.progress)/\($gate.target) pass=\($gate.pass) cycles=\($cycles) backup_age_h=\($backup_age) bar_age_ok=\(.last_bar_at != null)"' <<<"$metrics")

echo "$line"
bash scripts/ops/alert.sh "$line" info || true
