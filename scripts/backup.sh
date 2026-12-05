#!/usr/bin/env bash
# Logical backup of the control-plane database. Runs on the host, writes to
# data/backups and keeps the last seven dumps.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")
DEST="${BACKUP_DIR:-backups}"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

mkdir -p "$DEST"
target="$DEST/hermes-quant-$STAMP.sql.gz"
"${DC[@]}" exec -T postgres pg_dump -U "${POSTGRES_USER:-cloudquant}" -d "${POSTGRES_DB:-cloudquant}" | gzip > "$target"
test -s "$target" || { echo "backup: empty dump" >&2; exit 1; }
echo "backup: $target ($(du -h "$target" | cut -f1))"

ls -1t "$DEST"/hermes-quant-*.sql.gz 2>/dev/null | tail -n +8 | xargs -r rm --
