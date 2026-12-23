#!/usr/bin/env bash
# DESTRUCTIVE: replace the live database with a dump. Requires an explicit
# confirmation so it can never run from a typo or a cron job. The dump is
# restored and validated in a staging database first, the current database is
# snapshotted, and writers are restarted on every exit path.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

DUMP="${1:?usage: CONFIRM_RESTORE=yes scripts/ops/restore-live.sh <backup.sql.gz>}"
ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "restore-live: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
pg_pass="$(env_value POSTGRES_PASSWORD)"
case "$pg_pass" in
"" | change-me*)
	echo "restore-live: set a real POSTGRES_PASSWORD in $ENV_FILE" >&2
	exit 1
	;;
esac
DC=(docker compose --env-file "$ENV_FILE")
BACKUP_DIR="${BACKUP_DIR:-$(env_value BACKUP_DIR)}"
BACKUP_DIR="${BACKUP_DIR:-backups}"

[[ "${CONFIRM_RESTORE:-}" == "yes" ]] || {
	echo "restore-live: set CONFIRM_RESTORE=yes to proceed" >&2
	exit 1
}
test -s "$DUMP" || {
	echo "restore-live: dump not found" >&2
	exit 1
}
gzip -t "$DUMP" || {
	echo "restore-live: dump archive failed gzip integrity test — aborting before DROP" >&2
	exit 1
}

DB=$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_DB\"")
[[ "$DB" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || {
	echo "restore-live: invalid database name '$DB'" >&2
	exit 1
}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
STAGING="${DB}_restore_${STAMP}"
OLD="${DB}_old_${STAMP}"
FAILED="${STAGING}_failed"
if ((${#STAGING} > 63 || ${#OLD} > 63 || ${#FAILED} > 63)); then
	echo "restore-live: database name is too long for staging/old/rollback suffix" >&2
	exit 1
fi
mkdir -p "$BACKUP_DIR"
[[ -w "$BACKUP_DIR" ]] || {
	echo "restore-live: $BACKUP_DIR is not writable" >&2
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
validate_db() {
	local db="$1" migrations missing
	migrations=$(psql_query "$db" "SELECT count(*) FROM schema_migrations" | tr -d '[:space:]')
	if ! [[ "$migrations" =~ ^[0-9]+$ ]] || ((migrations == 0)); then
		echo "restore-live: $db has no schema_migrations" >&2
		return 1
	fi
	missing=$(psql_query "$db" "SELECT string_agg(t, ',') FROM unnest(ARRAY['schema_migrations','accounts','workspaces','workspace_configs','bars','trades','intents','positions','fills','halts','proposals','postmortems','canonical_symbols','bootstrap_markers']) AS t WHERE to_regclass('public.' || t) IS NULL" | tr -d '[:space:]')
	[[ -z "$missing" ]] || {
		echo "restore-live: $db missing required tables: $missing" >&2
		return 1
	}
}

writers_stopped=0
staging_exists=0
old_exists=0
swapped=0
snapshot_tmp=""

cleanup() {
	local rc=$?
	trap - EXIT INT TERM
	if ((rc != 0)); then
		if ((swapped == 1 && old_exists == 1)); then
			echo "restore-live: rolling back to previous database" >&2
			if psql_admin "ALTER DATABASE \"$DB\" RENAME TO \"$FAILED\"" >/dev/null 2>&1; then
				if psql_admin "ALTER DATABASE \"$OLD\" RENAME TO \"$DB\"" >/dev/null 2>&1; then
					if ! psql_admin "DROP DATABASE IF EXISTS \"$FAILED\"" >/dev/null 2>&1; then
						echo "restore-live: warning: rolled back but could not drop $FAILED" >&2
					fi
					swapped=0
					old_exists=0
				else
					echo "restore-live: rollback failed: could not rename $OLD to $DB; restored copy remains in $FAILED" >&2
				fi
			else
				echo "restore-live: rollback failed: could not rename $DB to $FAILED; previous database remains as $OLD" >&2
			fi
		elif ((old_exists == 1)); then
			if psql_admin "ALTER DATABASE \"$OLD\" RENAME TO \"$DB\"" >/dev/null 2>&1; then
				old_exists=0
			else
				echo "restore-live: rollback failed: could not rename $OLD to $DB" >&2
			fi
		fi
		if ((staging_exists == 1)); then
			psql_admin "DROP DATABASE IF EXISTS \"$STAGING\"" >/dev/null 2>&1 || true
			staging_exists=0
		fi
	fi
	if [[ -n "$snapshot_tmp" ]]; then
		rm -f "$snapshot_tmp"
	fi
	if ((writers_stopped == 1)); then
		echo "restore-live: restarting writers" >&2
		"${DC[@]}" start backup core brain >/dev/null 2>&1 || true
		writers_stopped=0
	fi
	exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "restore-live: validating dump in staging database $STAGING"
psql_admin "DROP DATABASE IF EXISTS \"$STAGING\"" >/dev/null
psql_admin "CREATE DATABASE \"$STAGING\"" >/dev/null
staging_exists=1
gunzip -c "$DUMP" | "${DC[@]}" exec -T postgres sh -c \
	"psql -v ON_ERROR_STOP=1 --single-transaction -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$STAGING" >/dev/null
validate_db "$STAGING"

snapshot="$BACKUP_DIR/pre-restore-$STAMP.sql.gz"
snapshot_tmp="$snapshot.tmp.$$"
echo "restore-live: snapshotting current database to $snapshot"
if ! "${DC[@]}" exec -T postgres sh -c "pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\"" | gzip >"$snapshot_tmp"; then
	echo "restore-live: pre-restore snapshot failed; aborting before stopping writers" >&2
	exit 1
fi
if ! test -s "$snapshot_tmp" || ! gzip -t "$snapshot_tmp"; then
	echo "restore-live: pre-restore snapshot failed integrity check; aborting" >&2
	exit 1
fi
mv "$snapshot_tmp" "$snapshot"
snapshot_tmp=""

echo "restore-live: stopping writers"
writers_stopped=1
"${DC[@]}" stop core brain backup >/dev/null

echo "restore-live: replacing $DB from $DUMP"
psql_admin "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB' AND pid <> pg_backend_pid()" >/dev/null
psql_admin "ALTER DATABASE \"$DB\" RENAME TO \"$OLD\"" >/dev/null
old_exists=1
psql_admin "ALTER DATABASE \"$STAGING\" RENAME TO \"$DB\"" >/dev/null
staging_exists=0
swapped=1
validate_db "$DB"
if ! psql_admin "DROP DATABASE IF EXISTS \"$OLD\"" >/dev/null; then
	echo "restore-live: warning: could not drop previous database $OLD" >&2
fi
old_exists=0

echo "restore-live: restarting writers"
"${DC[@]}" start backup core brain >/dev/null
writers_stopped=0
ready=0
for _ in $(seq 1 45); do
	if timeout 5 "${DC[@]}" exec -T core curl -fsS --max-time 2 http://127.0.0.1:8080/api/metrics >/dev/null 2>&1 &&
		timeout 5 "${DC[@]}" exec -T brain python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8081/healthz',timeout=2)" >/dev/null 2>&1; then
		ready=1
		break
	fi
	sleep 1
done
if ((ready == 0)); then
	echo "restore-live: warning: core/brain not healthy within 45s; check scripts/ops/health.sh" >&2
fi
tables=$(psql_query "$DB" "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'" | tr -d '[:space:]')
echo "restore-live: done ($tables tables; pre-restore snapshot $snapshot); run scripts/ops/health.sh"
