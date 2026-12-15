#!/usr/bin/env bash

set -uo pipefail

readonly KASM_PORT="${CUSTOM_PORT:-3000}"
readonly MT5_SERVER_PORT="${MT5_SERVER_PORT:-8001}"
readonly MT5_ENABLE_VNC="${MT5_ENABLE_VNC:-1}"

port_is_open() {
	local host="$1"
	local port="$2"
	(exec 3<>"/dev/tcp/$host/$port") >/dev/null 2>&1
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
if ! pgrep -fi 'terminal64\.exe' >/dev/null 2>&1; then
	printf 'MetaTrader 5 (terminal64.exe) is not running\n' >&2
	status=1
fi
exit "$status"
