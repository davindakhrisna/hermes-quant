#!/usr/bin/env bash
# Logical backup of the control-plane database. Runs on the host, writes to
# backups/ and keeps the last seven dumps.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "backup: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
pg_pass="$(env_value POSTGRES_PASSWORD)"
case "$pg_pass" in
"" | change-me*)
	echo "backup: set a real POSTGRES_PASSWORD in $ENV_FILE" >&2
	exit 1
	;;
esac

DC=(docker compose --env-file "$ENV_FILE")
DEST="${BACKUP_DIR:-$(env_value BACKUP_DIR)}"
DEST="${DEST:-backups}"
KEEP="${BACKUP_KEEP:-$(env_value BACKUP_KEEP)}"
KEEP="${KEEP:-7}"
case "$KEEP" in
'' | *[!0-9]* | 0)
	echo "backup: BACKUP_KEEP must be a positive integer" >&2
	exit 1
	;;
esac
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

mkdir -p "$DEST"
[[ -w "$DEST" ]] || {
	echo "backup: $DEST is not writable" >&2
	exit 1
}
target="$DEST/hermes-quant-$STAMP.sql.gz"
tmp="$target.tmp.$$"
cleanup() { rm -f "$tmp"; }
trap cleanup EXIT

timeout "${BACKUP_TIMEOUT:-3600}" "${DC[@]}" exec -T postgres sh -c \
	"pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\"" | gzip >"$tmp"
test -s "$tmp" || {
	echo "backup: empty dump" >&2
	exit 1
}
gzip -t "$tmp" || {
	echo "backup: dump failed integrity check" >&2
	exit 1
}
mv "$tmp" "$target"
echo "backup: $target ($(du -h "$target" | cut -f1))"

find "$DEST" -maxdepth 1 -type f -name 'hermes-quant-*.sql.gz' -printf '%T@ %p\n' |
	sort -nr | tail -n +"$((KEEP + 1))" | cut -d' ' -f2- | xargs -r rm --
