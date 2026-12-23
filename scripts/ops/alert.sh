#!/usr/bin/env bash
# Optional outbound alert. Sends a JSON POST when ALERT_WEBHOOK_URL is set in
# the environment or .env; otherwise logs a warning instead of failing silently.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

URL="${ALERT_WEBHOOK_URL:-}"
if [[ -z "$URL" && -f "$ENV_FILE" ]]; then
	URL="$(env_value ALERT_WEBHOOK_URL)"
fi
if [[ -z "$URL" ]]; then
	echo "alert: ALERT_WEBHOOK_URL is not set; skipping delivery" >&2
	if [[ "${ALERT_REQUIRE_WEBHOOK:-0}" == "1" ]]; then
		exit 1
	fi
	exit 0
fi
case "$URL" in
http://* | https://*) ;;
*)
	echo "alert: ALERT_WEBHOOK_URL must be an http(s) URL" >&2
	exit 1
	;;
esac

for cmd in jq curl; do
	command -v "$cmd" >/dev/null 2>&1 || {
		echo "alert: prerequisite $cmd is not installed" >&2
		exit 1
	}
done

MESSAGE="${1:-hermes-quant alert}"
LEVEL="${2:-warning}"

payload=$(jq -n --arg text "$MESSAGE" --arg level "$LEVEL" \
	--arg host "$(hostname)" --arg at "$(date -u +%FT%TZ)" \
	'{text: $text, level: $level, host: $host, at: $at}')

if ! curl --fail --silent --show-error --max-time 10 -X POST \
	-H 'Content-Type: application/json' -d "$payload" "$URL" >/dev/null; then
	echo "alert: webhook delivery failed" >&2
	exit 1
fi
