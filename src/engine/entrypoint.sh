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

SUPERVISORS=()
START_PID=0

cleanup() {
	local pid
	if ((START_PID > 0)); then
		kill -TERM "$START_PID" 2>/dev/null || true
	fi
	for pid in "${SUPERVISORS[@]}"; do
		kill -TERM "$pid" 2>/dev/null || true
	done
	for pid in "${SUPERVISORS[@]}"; do
		wait "$pid" 2>/dev/null || true
	done
	if ((START_PID > 0)); then
		wait "$START_PID" 2>/dev/null || true
	fi
	pkill -TERM -P "$$" 2>/dev/null || true
}

supervise() {
	local name="$1"
	shift
	(
		child_pid=0
		stopping=0
		trap 'stopping=1; if ((child_pid > 0)); then kill "$child_pid" 2>/dev/null || true; fi' TERM INT
		while ((stopping == 0)); do
			"$@" &
			child_pid=$!
			child_status=0
			if wait "$child_pid"; then
				child_status=0
			else
				child_status=$?
			fi
			child_pid=0
			if ((stopping != 0)); then
				break
			fi
			printf '[entrypoint] %s exited with status %s; restarting\n' "$name" "$child_status" >&2
			sleep 1 &
			sleep_pid=$!
			if wait "$sleep_pid"; then
				:
			else
				true
			fi
		done
	) &
	SUPERVISORS+=("$!")
}

trap cleanup TERM INT

run_xvfb() {
	rm -f "/tmp/.X${DISPLAY#:}-lock"
	Xvfb "$DISPLAY" -screen 0 "$XVFB_SCREEN" -ac +extension RENDER -noreset
}

supervise "Xvfb" run_xvfb

attempt=0
display_number="${DISPLAY#:}"
until [ -S "/tmp/.X11-unix/X${display_number}" ]; do
	attempt=$((attempt + 1))
	if [ "$attempt" -gt 30 ]; then
		printf 'entrypoint: Xvfb failed to start on %s\n' "$DISPLAY" >&2
		exit 1
	fi
	sleep 0.5
done

# Start the window manager even without VNC so xdotool can activate and focus
# MetaTrader dialogs in HERETIC mode.
supervise "openbox" openbox

if ((vnc_enabled == 1)); then
	if [[ -z "${PASSWORD:-}" ]]; then
		printf '[entrypoint] PASSWORD is required to protect the VNC desktop\n' >&2
		exit 1
	fi
	vnc_passwd="$HOME/.vnc/passwd"
	mkdir -p "$(dirname "$vnc_passwd")"
	if ! x11vnc -storepasswd "$PASSWORD" "$vnc_passwd" >/dev/null 2>&1; then
		printf '[entrypoint] failed to write VNC password file\n' >&2
		exit 1
	fi
	chmod 600 "$vnc_passwd"
	# Bind VNC strictly to container loopback; disable XDamage/XRecord on Xvfb to prevent cursor/input freezes in Wine.
	supervise "x11vnc" x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -localhost -rfbauth "$vnc_passwd" -noxdamage -noxrecord -xkb -quiet
	supervise "websockify" websockify --web /usr/share/novnc "$VNC_WEB_PORT" 127.0.0.1:5900
fi

/engine/start.sh &
START_PID=$!
set +e
wait "$START_PID"
start_status=$?
set -e
START_PID=0
if ((start_status != 0)); then
	printf '[entrypoint] /engine/start.sh failed with status %s; exiting container\n' "$start_status" >&2
	exit "$start_status"
fi
printf '[entrypoint] /engine/start.sh bootstrap completed; supervising\n' >&2
wait || true
