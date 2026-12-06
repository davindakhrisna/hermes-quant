#!/usr/bin/env bash
# DESTRUCTIVE: replace the live database with a dump. Requires an explicit
# confirmation so it can never run from a typo or a cron job.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

DUMP="${1:?usage: CONFIRM_RESTORE=yes scripts/ops/restore-live.sh <backup.sql.gz>}"
ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")
USER="${POSTGRES_USER:-cloudquant}"
DB="${POSTGRES_DB:-cloudquant}"

[[ "${CONFIRM_RESTORE:-}" == "yes" ]] || { echo "restore-live: set CONFIRM_RESTORE=yes to proceed" >&2; exit 1; }
test -s "$DUMP" || { echo "restore-live: dump not found" >&2; exit 1; }

echo "restore-live: stopping writers"
"${DC[@]}" stop core brain runner news backup >/dev/null

echo "restore-live: replacing $DB from $DUMP"
"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB' AND pid <> pg_backend_pid()" >/dev/null
"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null
"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "CREATE DATABASE $DB" >/dev/null
gunzip -c "$DUMP" | "${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" >/dev/null

echo "restore-live: restarting writers"
"${DC[@]}" start backup core brain runner news >/dev/null
sleep 8
tables=$("${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
echo "restore-live: done ($tables tables); run scripts/ops/health.sh"
