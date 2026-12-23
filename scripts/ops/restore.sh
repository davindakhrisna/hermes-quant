#!/usr/bin/env bash
# Restore a dump into a scratch database. The live database is never touched.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

DUMP="${1:?usage: scripts/ops/restore.sh <backup.sql.gz> [target_db]}"
TARGET="${2:-cloudquant_restore}"
ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "restore: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
pg_pass="$(env_value POSTGRES_PASSWORD)"
case "$pg_pass" in
"" | change-me*)
	echo "restore: set a real POSTGRES_PASSWORD in $ENV_FILE" >&2
	exit 1
	;;
esac
DC=(docker compose --env-file "$ENV_FILE")

test -s "$DUMP" || {
	echo "restore: dump not found" >&2
	exit 1
}
gzip -t "$DUMP" || {
	echo "restore: dump archive failed gzip integrity test" >&2
	exit 1
}
[[ "$TARGET" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || {
	echo "restore: target database name is invalid" >&2
	exit 1
}
[[ "$TARGET" == *"_restore"* ]] || {
	echo "restore: target must contain _restore" >&2
	exit 1
}

psql_admin() {
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d postgres -c \"\$1\"" sh "$1"
}
psql_query() {
	local db="$1" sql="$2"
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\" -tAc \"\$2\"" sh "$db" "$sql"
}

ok=0
cleanup() {
	if [[ "$ok" != "1" ]]; then
		psql_admin "DROP DATABASE IF EXISTS \"$TARGET\"" >/dev/null 2>&1 || true
	fi
}
trap cleanup EXIT

psql_admin "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$TARGET' AND pid <> pg_backend_pid()" >/dev/null
psql_admin "DROP DATABASE IF EXISTS \"$TARGET\"" >/dev/null
psql_admin "CREATE DATABASE \"$TARGET\"" >/dev/null

gunzip -c "$DUMP" | "${DC[@]}" exec -T postgres sh -c \
	"psql -v ON_ERROR_STOP=1 --single-transaction -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$TARGET" >/dev/null

migrations=$(psql_query "$TARGET" "SELECT count(*) FROM schema_migrations" | tr -d '[:space:]')
if ! [[ "$migrations" =~ ^[0-9]+$ ]] || ((migrations == 0)); then
	echo "restore: schema_migrations is empty" >&2
	exit 1
fi
missing=$(psql_query "$TARGET" "SELECT string_agg(t, ',') FROM unnest(ARRAY['schema_migrations','accounts','workspaces','workspace_configs','bars','trades','intents','positions','fills','halts','proposals','postmortems','canonical_symbols','bootstrap_markers']) AS t WHERE to_regclass('public.' || t) IS NULL" | tr -d '[:space:]')
[[ -z "$missing" ]] || {
	echo "restore: missing required tables: $missing" >&2
	exit 1
}
tables=$(psql_query "$TARGET" "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'" | tr -d '[:space:]')
ok=1
echo "restore: $DUMP -> $TARGET ($tables tables, $migrations migrations)"
