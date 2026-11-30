#!/usr/bin/env bash
#
# Container healthcheck: both user-facing services must be listening.
# Plain bash /dev/tcp keeps this dependency-free (no curl, ss or netcat).

set -uo pipefail

readonly KASM_PORT="${CUSTOM_PORT:-3000}"
readonly MT5_SERVER_PORT="${MT5_SERVER_PORT:-8001}"

port_is_open() {
    local host="$1"
    local port="$2"
    (exec 3<>"/dev/tcp/$host/$port") >/dev/null 2>&1
}

status=0
if ! port_is_open 127.0.0.1 "$KASM_PORT"; then
    printf 'KasmVNC is not listening on port %s\n' "$KASM_PORT" >&2
    status=1
fi
if ! port_is_open 127.0.0.1 "$MT5_SERVER_PORT"; then
    printf 'mt5linux is not listening on port %s\n' "$MT5_SERVER_PORT" >&2
    status=1
fi
exit "$status"
