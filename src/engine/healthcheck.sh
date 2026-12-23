#!/usr/bin/env bash

set -uo pipefail

readonly KASM_PORT="${CUSTOM_PORT:-3000}"
readonly MT5_SERVER_PORT="${MT5_SERVER_PORT:-8001}"
readonly MT5_GUI_AGENT_PORT="${MT5_GUI_AGENT_PORT:-8091}"
readonly MT5_WIN_GUI_PORT="${MT5_WIN_GUI_PORT:-8092}"
readonly MT5_ENABLE_VNC="${MT5_ENABLE_VNC:-1}"

port_is_open() {
	local host="$1"
	local port="$2"
	(exec 3<>"/dev/tcp/$host/$port") >/dev/null 2>&1
}

http_health() {
	local host="$1"
	local port="$2"
	local path="$3"
	local name="$4"
	local url="http://${host}:${port}${path}"
	local response status body
	if ! response="$(curl --silent --show-error --max-time 4 --write-out $'\n%{http_code}' "$url" 2>&1)"; then
		printf '%s health endpoint unreachable at %s: %s\n' "$name" "$url" "$response" >&2
		return 1
	fi
	status="${response##*$'\n'}"
	body="${response%$'\n'*}"
	if [[ "$status" != "200" ]]; then
		printf '%s unhealthy at %s: HTTP %s %s\n' "$name" "$url" "$status" "$body" >&2
		return 1
	fi
}

status=0
case "$MT5_ENABLE_VNC" in
1 | true | TRUE | True | yes | YES | Yes)
	if ! port_is_open 127.0.0.1 "$KASM_PORT"; then
		printf 'KasmVNC is not listening on port %s\n' "$KASM_PORT" >&2
		status=1
	fi
	;;
esac
if ! port_is_open 127.0.0.1 "$MT5_SERVER_PORT"; then
	printf 'mt5linux is not listening on port %s\n' "$MT5_SERVER_PORT" >&2
	status=1
fi
if ! port_is_open 127.0.0.1 "$MT5_GUI_AGENT_PORT"; then
	printf 'MT5 GUI agent is not listening on port %s\n' "$MT5_GUI_AGENT_PORT" >&2
	status=1
elif ! http_health 127.0.0.1 "$MT5_GUI_AGENT_PORT" /healthz "MT5 GUI agent"; then
	status=1
fi
if ! port_is_open 127.0.0.1 "$MT5_WIN_GUI_PORT"; then
	printf 'MT5 Win32 GUI helper is not listening on port %s\n' "$MT5_WIN_GUI_PORT" >&2
	status=1
elif ! http_health 127.0.0.1 "$MT5_WIN_GUI_PORT" /healthz "MT5 Win32 GUI helper"; then
	status=1
fi
if ! pgrep -fi 'terminal64\.exe' >/dev/null 2>&1; then
	printf 'MetaTrader 5 (terminal64.exe) is not running\n' >&2
	status=1
fi
exit "$status"
