#!/bin/sh
# Healthcheck for the backup service: a recent non-empty dump exists and the
# last dump attempt did not fail.
set -eu

DEST="${BACKUP_DIR:-/backups}"
DUMP_TIMEOUT="${BACKUP_DUMP_TIMEOUT:-3600}"

case "$DUMP_TIMEOUT" in
'' | *[!0-9]*)
	echo "backup: BACKUP_DUMP_TIMEOUT must be a positive integer" >&2
	exit 1
	;;
esac
if [ "$DUMP_TIMEOUT" -le 0 ]; then
	echo "backup: BACKUP_DUMP_TIMEOUT must be greater than zero" >&2
	exit 1
fi
if [ ! -d "$DEST" ]; then
	echo "backup: missing $DEST" >&2
	exit 1
fi
max_in_progress_min=$(( (DUMP_TIMEOUT + 59) / 60 + 5 ))
if [ -f "$DEST/.backup-in-progress" ] &&
	find "$DEST" -maxdepth 1 -type f -name '.backup-in-progress' -mmin -"$max_in_progress_min" 2>/dev/null | grep -q .; then
	exit 0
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
