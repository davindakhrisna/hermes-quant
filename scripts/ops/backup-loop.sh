#!/bin/sh
# Daily pg_dump loop for the backup service. Writes a dump only after gzip -t
# confirms it is readable, retries failures with bounded backoff, and prunes
# old files.
set -eu

DEST="${BACKUP_DIR:-/backups}"
KEEP="${BACKUP_KEEP:-7}"
INTERVAL="${BACKUP_INTERVAL:-86400}"
RETRY_SECONDS="${BACKUP_RETRY_SECONDS:-300}"
MAX_RETRIES="${BACKUP_MAX_RETRIES:-5}"
RETRY_MAX="${BACKUP_RETRY_MAX_SECONDS:-900}"
ONCE="${BACKUP_ONCE:-0}"
FAIL_MARKER="$DEST/.backup-failed"
IN_PROGRESS_MARKER="$DEST/.backup-in-progress"
TMP_SQL=""
TMP_GZ=""

cleanup_tmp() {
	[ -n "$TMP_SQL" ] && rm -f "$TMP_SQL"
	[ -n "$TMP_GZ" ] && rm -f "$TMP_GZ"
}

on_signal() {
	cleanup_tmp
	rm -f "$IN_PROGRESS_MARKER"
	exit 0
}

sleep_for() {
	sleep "$1" &
	wait $!
}

validate_uint() {
	case "$2" in
	'' | *[!0-9]*)
		echo "backup: $1 must be a positive integer (got '$2')" >&2
		exit 1
		;;
	esac
	if [ "$2" -eq 0 ]; then
		echo "backup: $1 must be greater than zero" >&2
		exit 1
	fi
}

validate_uint KEEP "$KEEP"
validate_uint INTERVAL "$INTERVAL"
validate_uint RETRY_SECONDS "$RETRY_SECONDS"
validate_uint MAX_RETRIES "$MAX_RETRIES"
validate_uint RETRY_MAX "$RETRY_MAX"

mkdir -p "$DEST"
if ! touch "$DEST/.write-test.$$" 2>/dev/null; then
	echo "backup: $DEST is not writable by uid $(id -u):$(id -g); run scripts/ops/bootstrap-host.sh and check UID/GID in .env" >&2
	exit 1
fi
rm -f "$DEST/.write-test.$$"

trap cleanup_tmp 0
trap on_signal TERM INT

prune() {
	find "$DEST" -maxdepth 1 -type f -name 'hermes-quant-*.sql.gz' -exec stat -c '%Y %n' {} + 2>/dev/null |
		sort -nr | tail -n +"$((KEEP + 1))" | cut -d' ' -f2- | xargs -r rm --
}

attempt_dump() {
	stamp=$(date -u +%Y%m%dT%H%M%SZ)
	sql_tmp="$DEST/.hermes-quant-$stamp.sql.tmp"
	tmp="$DEST/.hermes-quant-$stamp.sql.gz.tmp"
	TMP_SQL="$sql_tmp"
	TMP_GZ="$tmp"
	out="$DEST/hermes-quant-$stamp.sql.gz"
	# Dump to an uncompressed temp file first so pg_dump failures are never
	# masked by a missing pipefail in POSIX /bin/sh.
	if pg_dump >"$sql_tmp" && [ -s "$sql_tmp" ] && gzip -c "$sql_tmp" >"$tmp" && gzip -t "$tmp"; then
		rm -f "$sql_tmp"
		TMP_SQL=""
		if ! mv "$tmp" "$out"; then
			rm -f "$tmp"
			TMP_GZ=""
			echo "backup: could not publish $out" >&2
			return 1
		fi
		TMP_GZ=""
		rm -f "$FAIL_MARKER"
		echo "backup: wrote $out"
		return 0
	fi
	rm -f "$sql_tmp" "$tmp"
	TMP_SQL=""
	TMP_GZ=""
	echo "backup: dump failed integrity check" >&2
	return 1
}

while true; do
	touch "$IN_PROGRESS_MARKER"
	rm -f "$FAIL_MARKER"
	if attempt_dump; then
		prune
		rm -f "$IN_PROGRESS_MARKER"
		if [ "$ONCE" = "1" ]; then
			exit 0
		fi
		sleep_for "$INTERVAL"
		continue
	fi
	attempt=1
	delay="$RETRY_SECONDS"
	while [ "$attempt" -lt "$MAX_RETRIES" ]; do
		sleep_for "$delay"
		touch "$IN_PROGRESS_MARKER"
		if attempt_dump; then
			prune
			rm -f "$IN_PROGRESS_MARKER" "$FAIL_MARKER"
			attempt=0
			break
		fi
		attempt=$((attempt + 1))
		delay=$((delay * 2))
		if [ "$delay" -gt "$RETRY_MAX" ]; then
			delay="$RETRY_MAX"
		fi
	done
	if [ "$attempt" -eq 0 ]; then
		if [ "$ONCE" = "1" ]; then
			exit 0
		fi
		sleep_for "$INTERVAL"
		continue
	fi
	rm -f "$IN_PROGRESS_MARKER"
	printf '%s dump failed after %s attempts\n' "$(date -u +%FT%TZ)" "$MAX_RETRIES" >"$FAIL_MARKER" 2>/dev/null || true
	if [ "$ONCE" = "1" ]; then
		exit 1
	fi
	sleep_for "$RETRY_SECONDS"
done
