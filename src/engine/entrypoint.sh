#!/usr/bin/env bash
set -Eeuo pipefail

export DISPLAY="${DISPLAY:-:0}"
export HOME="${HOME:-/config}"
export WINEPREFIX="${WINEPREFIX:-/config/.wine}"
readonly VNC_WEB_PORT="${CUSTOM_PORT:-3000}"
readonly MT5_ENABLE_VNC="${MT5_ENABLE_VNC:-1}"

vnc_enabled=0
case "$MT5_ENABLE_VNC" in
1 | true | TRUE | True | yes | YES | Yes)
	vnc_enabled=1
	;;
esac

if [[ -n "${MT5_XVFB_SCREEN:-}" ]]; then
	XVFB_SCREEN="$MT5_XVFB_SCREEN"
elif ((vnc_enabled == 1)); then
	XVFB_SCREEN="1280x800x24"
else
	XVFB_SCREEN="800x600x16"
fi

mkdir -p "$HOME" "$WINEPREFIX" /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix

rm -f /tmp/.X0-lock
Xvfb "$DISPLAY" -screen 0 "$XVFB_SCREEN" -ac +extension RENDER -noreset &

attempt=0
until [ -S /tmp/.X11-unix/X0 ]; do
	attempt=$((attempt + 1))
	if [ "$attempt" -gt 30 ]; then
		printf 'entrypoint: Xvfb failed to start on %s\n' "$DISPLAY" >&2
		exit 1
	fi
	sleep 0.5
done

# Start the window manager even without VNC so xdotool can activate and focus
# MetaTrader dialogs in HERETIC mode.
openbox &

if ((vnc_enabled == 1)); then
	# Bind VNC strictly to container loopback; disable XDamage/XRecord on Xvfb to prevent cursor/input freezes in Wine.
	x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -localhost -nopw -noxdamage -noxrecord -xkb -quiet &

	websockify --web /usr/share/novnc "$VNC_WEB_PORT" 127.0.0.1:5900 &
fi

/engine/start.sh

# Keep container alive supervising background MT5 + RPyC (+ optional noVNC) processes.
wait
