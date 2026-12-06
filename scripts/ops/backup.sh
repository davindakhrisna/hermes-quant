#!/usr/bin/env bash
# Logical backup of the control-plane database. Runs on the host, writes to
# data/backups and keeps the last seven dumps.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")
DEST="${BACKUP_DIR:-backups}"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

mkdir -p "$DEST"
target="$DEST/hermes-quant-$STAMP.sql.gz"
tmp="$target.tmp"
"${DC[@]}" exec -T postgres pg_dump -U "${POSTGRES_USER:-cloudquant}" -d "${POSTGRES_DB:-cloudquant}" | gzip > "$tmp"
test -s "$tmp" || { rm -f "$tmp"; echo "backup: empty dump" >&2; exit 1; }
gzip -t "$tmp" || { rm -f "$tmp"; echo "backup: dump failed integrity check" >&2; exit 1; }
mv "$tmp" "$target"
echo "backup: $target ($(du -h "$target" | cut -f1))"

find "$DEST" -maxdepth 1 -name 'hermes-quant-*.sql.gz' -printf '%T@ %p\n' 2>/dev/null | sort -nr | tail -n +8 | cut -d' ' -f2- | xargs -r rm --