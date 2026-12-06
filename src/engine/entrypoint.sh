#!/usr/bin/env bash
set -Eeuo pipefail

export DISPLAY="${DISPLAY:-:0}"
export HOME="${HOME:-/config}"
export WINEPREFIX="${WINEPREFIX:-/config/.wine}"
readonly VNC_WEB_PORT="${CUSTOM_PORT:-3000}"

mkdir -p "$HOME" "$WINEPREFIX" /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix

rm -f /tmp/.X0-lock
Xvfb "$DISPLAY" -screen 0 1280x800x24 -ac +extension RENDER -noreset &

attempt=0
until [ -S /tmp/.X11-unix/X0 ]; do
	attempt=$((attempt + 1))
	if [ "$attempt" -gt 30 ]; then
		printf 'entrypoint: Xvfb failed to start on %s\n' "$DISPLAY" >&2
		exit 1
	fi
	sleep 0.5
done

openbox &

# Bind VNC strictly to container loopback; disable XDamage/XRecord on Xvfb to prevent cursor/input freezes in Wine.
x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -localhost -nopw -noxdamage -noxrecord -xkb -quiet &

websockify --web /usr/share/novnc "$VNC_WEB_PORT" 127.0.0.1:5900 &

/engine/start.sh

# Keep container alive supervising background MT5 + RPyC + noVNC processes.
wait
