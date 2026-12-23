#!/usr/bin/env bash
# Cron-friendly watchdog: probe the stack and restart services that are down
# or unhealthy. MT5 is never restarted automatically because its session lives
# in the Wine prefix.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
DC=(docker compose --env-file "$ENV_FILE" --profile hermes)
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
LOG_DIR="${WATCHDOG_LOG_DIR:-$(env_value WATCHDOG_LOG_DIR)}"
LOG_DIR="${LOG_DIR:-backups}"
LOG="$LOG_DIR/watchdog.log"
STATE="$LOG_DIR/watchdog.alert"
RESTART_STATE="$LOG_DIR/watchdog.restarts"
LOCK_FILE="${WATCHDOG_LOCK:-/tmp/hermes-quant-watchdog.lock}"
COOLDOWN="${WATCHDOG_RESTART_COOLDOWN:-$(env_value WATCHDOG_RESTART_COOLDOWN)}"
COOLDOWN="${COOLDOWN:-300}"
LOG_MAX_LINES="${WATCHDOG_LOG_MAX_LINES:-$(env_value WATCHDOG_LOG_MAX_LINES)}"
LOG_MAX_LINES="${LOG_MAX_LINES:-2000}"
LOG_MAX_BYTES="${WATCHDOG_LOG_MAX_BYTES:-$(env_value WATCHDOG_LOG_MAX_BYTES)}"
LOG_MAX_BYTES="${LOG_MAX_BYTES:-1048576}"
HEALTH_TIMEOUT="${WATCHDOG_HEALTH_TIMEOUT:-$(env_value WATCHDOG_HEALTH_TIMEOUT)}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-30}"
CMD_TIMEOUT="${WATCHDOG_CMD_TIMEOUT:-$(env_value WATCHDOG_CMD_TIMEOUT)}"
CMD_TIMEOUT="${CMD_TIMEOUT:-60}"

for cmd in docker jq timeout flock date awk; do
	command -v "$cmd" >/dev/null 2>&1 || {
		echo "watchdog: prerequisite $cmd is not installed" >&2
		exit 1
	}
done
docker compose version >/dev/null 2>&1 || {
	echo "watchdog: docker compose v2 is not available" >&2
	exit 1
}
[[ -f "$ENV_FILE" ]] || {
	echo "watchdog: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
mkdir -p "$LOG_DIR"
[[ -w "$LOG_DIR" ]] || {
	echo "watchdog: $LOG_DIR is not writable" >&2
	exit 1
}

exec 9>"$LOCK_FILE"
flock -n 9 || exit 0

log() {
	printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG"
}

rotate_log() {
	local lines bytes
	if [[ -f "$LOG" ]]; then
		lines=$(wc -l <"$LOG")
		bytes=$(wc -c <"$LOG")
		if ((lines > LOG_MAX_LINES || bytes > LOG_MAX_BYTES)); then
			tail -n "$((LOG_MAX_LINES / 2))" "$LOG" >"${LOG}.tmp" && mv "${LOG}.tmp" "$LOG"
		fi
	fi
}

if reason=$(timeout "$HEALTH_TIMEOUT" bash scripts/ops/health.sh 2>&1); then
	if [[ -s "$STATE" ]]; then
		prev=$(sed -n '2p' "$STATE" 2>/dev/null || true)
		[[ -n "$prev" ]] || prev=$(sed -n '1p' "$STATE" 2>/dev/null || true)
		if ! timeout 20 bash scripts/ops/alert.sh "hermes-quant recovered: $prev" info; then
			log "alert delivery failed for recovery"
		fi
		rm -f "$STATE"
	fi
	rotate_log
	exit 0
fi

reason=$(printf '%s\n' "$reason" | tail -n 1)
reason="${reason#unhealthy: }"
[[ -n "$reason" ]] || reason="health check failed"
key=$(printf '%s' "$reason" | sed -n 's/^\([^ :]*\).*/\1/p')
[[ -n "$key" ]] || key="$reason"
log "unhealthy: $reason"
last_key=$(sed -n '1p' "$STATE" 2>/dev/null || true)
if [[ "$key" != "$last_key" ]]; then
	if ! timeout 20 bash scripts/ops/alert.sh "hermes-quant unhealthy: $reason" critical; then
		log "alert delivery failed for $key"
	fi
fi
printf '%s\n%s\n' "$key" "$reason" >"$STATE"

now=$(date +%s)
for name in core brain bridge qdrant postgres backup hermes; do
	id=$(timeout "$CMD_TIMEOUT" "${DC[@]}" ps -a -q "$name" 2>/dev/null || true)
	if [[ -z "$id" ]]; then
		log "service $name container missing; not creating automatically"
		continue
	fi
	state=$(timeout "$CMD_TIMEOUT" docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || true)
	action=""
	case "$state" in
	healthy | running | starting) continue ;;
	unhealthy) action="restart" ;;
	exited | dead | created) action="up" ;;
	paused) action="unpause" ;;
	restarting | removing)
		log "service $name is $state; waiting"
		continue
		;;
	*)
		log "service $name has unknown state '${state:-unknown}'; skipping"
		continue
		;;
	esac
	last_restart=$(awk -v s="$name" '$1 == s { value = $2 } END { print value }' "$RESTART_STATE" 2>/dev/null || true)
	if [[ "$last_restart" =~ ^[0-9]+$ ]] && ((now - last_restart < COOLDOWN)); then
		log "service $name $state; restart suppressed by cooldown"
		continue
	fi
	tmp="$RESTART_STATE.tmp.$$"
	awk -v s="$name" '$1 != s' "$RESTART_STATE" 2>/dev/null >"$tmp" || true
	printf '%s %s\n' "$name" "$now" >>"$tmp"
	mv "$tmp" "$RESTART_STATE"
	if [[ "$action" == "restart" ]]; then
		log "restarting $name ($state)"
		if ! timeout "$CMD_TIMEOUT" "${DC[@]}" restart "$name" >>"$LOG" 2>&1; then
			log "restart failed for $name"
		fi
	elif [[ "$action" == "unpause" ]]; then
		log "unpausing $name ($state)"
		if ! timeout "$CMD_TIMEOUT" "${DC[@]}" unpause "$name" >>"$LOG" 2>&1; then
			log "unpause failed for $name"
		fi
	else
		log "starting $name ($state)"
		if ! timeout "$CMD_TIMEOUT" "${DC[@]}" up -d "$name" >>"$LOG" 2>&1; then
			log "start failed for $name"
		fi
	fi
done
rotate_log
