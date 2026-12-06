#!/usr/bin/env bash
# Restore a dump into a scratch database. The live database is never touched.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

DUMP="${1:?usage: scripts/ops/restore.sh <backup.sql.gz> [target_db]}"
TARGET="${2:-cloudquant_restore}"
ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
USER="${POSTGRES_USER:-cloudquant}"
DC=(docker compose --env-file "$ENV_FILE")

test -s "$DUMP" || { echo "restore: dump not found" >&2; exit 1; }
[[ "$TARGET" == *"_restore"* ]] || { echo "restore: target must contain _restore" >&2; exit 1; }

"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "DROP DATABASE IF EXISTS $TARGET" >/dev/null
"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "CREATE DATABASE $TARGET" >/dev/null
gunzip -c "$DUMP" | "${DC[@]}" exec -T postgres psql -U "$USER" -d "$TARGET" >/dev/null
tables=$("${DC[@]}" exec -T postgres psql -U "$USER" -d "$TARGET" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
echo "restore: $DUMP -> $TARGET ($tables tables)"
