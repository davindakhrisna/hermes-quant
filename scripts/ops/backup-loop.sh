#!/bin/sh
# Daily pg_dump loop for the backup service. Writes a dump only after gzip -t
# confirms it is readable, then prunes old files.
set -eu

DEST="${BACKUP_DIR:-/backups}"
KEEP="${BACKUP_KEEP:-7}"
INTERVAL="${BACKUP_INTERVAL:-86400}"

mkdir -p "$DEST"
while true; do
	stamp=$(date -u +%Y%m%dT%H%M%SZ)
	sql_tmp="$DEST/.hermes-quant-$stamp.sql.tmp"
	tmp="$DEST/.hermes-quant-$stamp.sql.gz.tmp"
	out="$DEST/hermes-quant-$stamp.sql.gz"
	# Dump to an uncompressed temp file first so pg_dump failures are never
	# masked by a missing pipefail in POSIX /bin/sh.
	if pg_dump >"$sql_tmp" && [ -s "$sql_tmp" ] && gzip -c "$sql_tmp" >"$tmp" && gzip -t "$tmp"; then
		rm -f "$sql_tmp"
		mv "$tmp" "$out"
		echo "backup: wrote $out"
	else
		rm -f "$sql_tmp" "$tmp"
		echo "backup: dump failed integrity check" >&2
	fi
	find "$DEST" -maxdepth 1 -type f -name 'hermes-quant-*.sql.gz' -exec stat -c '%Y %n' {} + 2>/dev/null |
		sort -nr | tail -n +"$((KEEP + 1))" | cut -d' ' -f2- | xargs -r rm --
	if [ "${BACKUP_ONCE:-0}" = "1" ]; then
		exit 0
	fi
	sleep "$INTERVAL"
done
