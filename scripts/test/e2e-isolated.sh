#!/usr/bin/env bash
# Run the full e2e suite against a throwaway database and a temporary core.
# The operator database is never opened; only the demo broker account is shared.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "e2e-isolated: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
DC=(docker compose --env-file "$ENV_FILE")

[[ "${E2E_CONFIRM:-}" == "yes" ]] || {
	echo "e2e-isolated: set E2E_CONFIRM=yes (the shared demo account will trade)" >&2
	exit 1
}
[[ "${E2E_MAINTENANCE:-}" == "yes" ]] || {
	echo "e2e-isolated: set E2E_MAINTENANCE=yes to confirm stopping live writers core/brain" >&2
	exit 1
}

psql_admin() {
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d postgres -c \"\$1\"" sh "$1"
}
psql_db() {
	local db="$1" sql="$2"
	"${DC[@]}" exec -T postgres sh -c \
		"psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\" -tAc \"\$2\"" sh "$db" "$sql"
}

USER=$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_USER\"")
PASS=$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_PASSWORD\"")
LIVE_DB=$("${DC[@]}" exec -T postgres sh -c "printf %s \"\$POSTGRES_DB\"")
[[ -n "$USER" && -n "$PASS" && -n "$LIVE_DB" ]] || {
	echo "e2e-isolated: cannot resolve postgres credentials from the postgres container" >&2
	exit 1
}
ENC_USER=$(jq -rn --arg v "$USER" '$v|@uri')
ENC_PASS=$(jq -rn --arg v "$PASS" '$v|@uri')
CORE_IMAGE="${HERMES_QUANT_CORE_IMAGE:-$("${DC[@]}" config --format json | jq -r '.services.core.image')}"
BRAIN_IMAGE="${HERMES_QUANT_BRAIN_IMAGE:-$("${DC[@]}" config --format json | jq -r '.services.brain.image')}"
[[ -n "$CORE_IMAGE" && -n "$BRAIN_IMAGE" ]] || {
	echo "e2e-isolated: cannot resolve core/brain images" >&2
	exit 1
}
ADMIN_TOKEN=$("${DC[@]}" exec -T core sh -c "printf %s \"\$CORE_ADMIN_TOKEN\"" 2>/dev/null || true)
DB="cloudquant_e2e"
CORE="e2e-core"
PG_CTR=$("${DC[@]}" ps -q postgres)
[[ -n "$PG_CTR" ]] || {
	echo "e2e-isolated: postgres container is not running" >&2
	exit 1
}
BR_CTR=$("${DC[@]}" ps -q bridge || true)
[[ -n "$BR_CTR" ]] || {
	echo "e2e-isolated: bridge container is not running" >&2
	exit 1
}
NET=$(docker inspect "$PG_CTR" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
CONTROL_NET=$(docker inspect "$BR_CTR" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' |
	tr ' ' '\n' | grep -E '(^|_)control$' | head -n 1 || true)
[[ -n "$NET" && -n "$CONTROL_NET" ]] || {
	echo "e2e-isolated: cannot resolve postgres/bridge networks" >&2
	exit 1
}

open_positions=$(psql_db "$LIVE_DB" "SELECT count(*) FROM positions" | tr -d '[:space:]')
[[ "$open_positions" == "0" ]] || {
	echo "e2e-isolated: live account is not flat ($open_positions open positions); flatten before stopping writers" >&2
	exit 1
}
halted=$(psql_db "$LIVE_DB" "SELECT halted FROM accounts WHERE id = 1" | tr -d '[:space:]')
[[ "$halted" == "f" || "$halted" == "false" ]] || {
	echo "e2e-isolated: live account is halted; clear halt before stopping writers" >&2
	exit 1
}
echo "e2e-isolated: maintenance confirmation E2E_MAINTENANCE=yes; live account flat and not halted"

writers_stopped=0
cleanup() {
	local rc=$?
	trap - EXIT INT TERM
	docker rm -f "$CORE" >/dev/null 2>&1 || true
	psql_admin "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB' AND pid <> pg_backend_pid()" >/dev/null 2>&1 || true
	psql_admin "DROP DATABASE IF EXISTS \"$DB\"" >/dev/null 2>&1 || true
	if ((writers_stopped == 1)); then
		"${DC[@]}" start core brain >/dev/null 2>&1 || true
		writers_stopped=0
	fi
	bash scripts/ops/health.sh >/dev/null 2>&1 || true
	exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "e2e-isolated: stopping live writers"
writers_stopped=1
"${DC[@]}" stop brain core >/dev/null

psql_admin "DROP DATABASE IF EXISTS \"$DB\"" >/dev/null
psql_admin "CREATE DATABASE \"$DB\"" >/dev/null

docker rm -f "$CORE" >/dev/null 2>&1 || true
docker create --name "$CORE" --network "$NET" \
	-e "DATABASE_URL=postgres://$ENC_USER:$ENC_PASS@postgres:5432/$DB?sslmode=disable" \
	-e "CORE_ADMIN_TOKEN=$ADMIN_TOKEN" \
	-e BROKER=http -e BRIDGE_URL=http://bridge:8090 \
	-e ACCOUNT_EQUITY=10000 -e ACCOUNT_MODE=hedging \
	-e DEFAULT_PAPER_SLOTS=0 \
	"$CORE_IMAGE" >/dev/null
docker network connect "$CONTROL_NET" "$CORE"
docker start "$CORE" >/dev/null
for _ in $(seq 1 30); do
	docker exec "$CORE" curl -sf http://127.0.0.1:8080/healthz >/dev/null 2>&1 && break
	sleep 1
done
docker exec "$CORE" curl -sf http://127.0.0.1:8080/healthz >/dev/null || {
	echo "e2e-isolated: temporary core did not start" >&2
	exit 1
}

# The scratch database starts empty; copy the recorded bars from the operator
# database (read-only) so the RSI sandbox has a realistic sample immediately.
"${DC[@]}" exec -T postgres sh -c "pg_dump -U \"\$POSTGRES_USER\" -d \"\$1\" --data-only --table=bars" sh "$LIVE_DB" |
	"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$DB" >/dev/null
# The resolved canonical -> broker symbol map is broker-account specific, so
# carry it over from the operator database as well.
psql_db "$DB" "TRUNCATE canonical_symbols" >/dev/null
"${DC[@]}" exec -T postgres sh -c "pg_dump -U \"\$POSTGRES_USER\" -d \"\$1\" --data-only --table=canonical_symbols" sh "$LIVE_DB" |
	"${DC[@]}" exec -T postgres sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$1\"" sh "$DB" >/dev/null

export E2E_DB="$DB"
export E2E_CORE_MODE=docker
export E2E_CORE_CTR="$CORE"
export E2E_RUNNER_MODE=docker
export E2E_CORE_INTERNAL="http://$CORE:8080"
export E2E_NET="$NET"
export E2E_RUNNER_IMAGE="$BRAIN_IMAGE"
export E2E_ADMIN_TOKEN="$ADMIN_TOKEN"
echo "e2e-isolated: running suite against $DB"
bash scripts/test/e2e.sh
