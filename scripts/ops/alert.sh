#!/usr/bin/env bash
# Optional outbound alert. Does nothing unless ALERT_WEBHOOK_URL is set, so the
# stack keeps working without any external service or API key.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

URL="${ALERT_WEBHOOK_URL:-}"
[[ -n "$URL" ]] || exit 0
MESSAGE="${1:-hermes-quant alert}"
LEVEL="${2:-warning}"

payload=$(jq -n --arg text "$MESSAGE" --arg level "$LEVEL" \
  --arg host "$(hostname)" --arg at "$(date -u +%FT%TZ)" \
  '{text: $text, level: $level, host: $host, at: $at}')

if ! curl -sS -m 5 -X POST -H 'Content-Type: application/json' -d "$payload" "$URL" >/dev/null; then
  echo "alert: webhook delivery failed" >&2
fi
