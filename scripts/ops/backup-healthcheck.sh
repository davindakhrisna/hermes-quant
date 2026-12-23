#!/bin/sh
# Healthcheck for the backup service: a recent non-empty dump exists and the
# last dump attempt did not fail.
set -eu

DEST="${BACKUP_DIR:-/backups}"

if [ ! -d "$DEST" ]; then
	echo "backup: missing $DEST" >&2
	exit 1
fi
if [ -f "$DEST/.backup-in-progress" ]; then
	dump_pid=$(cat "$DEST/.backup-in-progress" 2>/dev/null || true)
	case "$dump_pid" in
	'' | *[!0-9]*) ;;
	*)
		if kill -0 "$dump_pid" 2>/dev/null &&
			[ -r "/proc/$dump_pid/cmdline" ] &&
			tr '\0' ' ' <"/proc/$dump_pid/cmdline" 2>/dev/null | grep -q 'pg_dump'; then
			exit 0
		fi
		;;
	esac
fi
if [ -e "$DEST/.backup-failed" ]; then
	echo "backup: last dump attempt failed" >&2
	exit 1
fi
latest=$(find "$DEST" -maxdepth 1 -type f -name 'hermes-quant-*.sql.gz' -exec stat -c '%Y %n' {} + 2>/dev/null |
	sort -nr | head -n 1 | cut -d' ' -f2- || true)
if [ -z "$latest" ]; then
	echo "backup: no dump found" >&2
	exit 1
fi
if [ ! -s "$latest" ]; then
	echo "backup: dump is empty" >&2
	exit 1
fi
if ! find "$DEST" -maxdepth 1 -type f -name 'hermes-quant-*.sql.gz' -mmin -1500 | head -n 1 | grep -q .; then
	echo "backup: latest dump older than 25h" >&2
	exit 1
fi
exit 0
