#!/usr/bin/env bash
# Cron-friendly watchdog: probe the stack and restart the services that are
# down or unhealthy. MT5 is never restarted automatically because its session
# lives in the Wine prefix.
set -euo pipefail

# Never overlap with a previous watchdog run started by cron.
if command -v flock >/dev/null 2>&1; then
	exec 9>/tmp/hermes-quant-watchdog.lock
	flock -n 9 || exit 0
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$([ -f .env ] && echo .env || echo .env.example)}"
DC=(docker compose --env-file "$ENV_FILE")
LOG_DIR="${WATCHDOG_LOG_DIR:-backups}"
LOG="$LOG_DIR/watchdog.log"
STATE="$LOG_DIR/watchdog.alert"
mkdir -p "$LOG_DIR"

if bash scripts/ops/health.sh >/dev/null 2>&1; then
	if [[ -s "$STATE" ]]; then
		bash scripts/ops/alert.sh "hermes-quant recovered: $(cat "$STATE")" info || true
		rm -f "$STATE"
	fi
	exit 0
fi

reason=$(bash scripts/ops/health.sh 2>&1 | tail -1 || true)
printf '%s unhealthy: %s\n' "$(date -u +%FT%TZ)" "$reason" >>"$LOG"
last=$(cat "$STATE" 2>/dev/null || true)
if [[ "$reason" != "$last" ]]; then
	bash scripts/ops/alert.sh "hermes-quant unhealthy: $reason" critical || true
	printf '%s' "$reason" >"$STATE"
fi

for name in core brain runner news bridge qdrant postgres; do
	id=$("${DC[@]}" ps -a -q "$name" 2>/dev/null || true)
	[[ -n "$id" ]] || continue
	state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")
	if [[ "$state" != "healthy" && "$state" != "running" && "$state" != "starting" ]]; then
		printf '%s restarting %s (%s)\n' "$(date -u +%FT%TZ)" "$name" "$state" >>"$LOG"
		"${DC[@]}" up -d "$name" >>"$LOG" 2>&1 || true
	fi
done
# Keep watchdog.log bounded so unattended VPS disks never fill.
if [[ -f "$LOG" ]] && (($(wc -l <"$LOG") > 2000)); then
	tail -n 1000 "$LOG" >"${LOG}.tmp" && mv "${LOG}.tmp" "$LOG"
fi
