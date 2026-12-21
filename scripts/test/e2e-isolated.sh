#!/usr/bin/env bash
# Run the full e2e suite against a throwaway database and a temporary core.
# The operator database is never opened; only the demo broker account is shared.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$([ -f .env ] && echo .env || echo .env.example)}"
DC=(docker compose --env-file "$ENV_FILE")
USER="${POSTGRES_USER:-$(sed -n 's/^POSTGRES_USER=//p' "$ENV_FILE" | head -1)}"
USER="${USER:-cloudquant}"
PASS="${POSTGRES_PASSWORD:-$(sed -n 's/^POSTGRES_PASSWORD=//p' "$ENV_FILE" | head -1)}"
ENV_CORE_IMAGE=$(sed -n 's/^HERMES_QUANT_CORE_IMAGE=//p' "$ENV_FILE" | head -1 || true)
ENV_BRAIN_IMAGE=$(sed -n 's/^HERMES_QUANT_BRAIN_IMAGE=//p' "$ENV_FILE" | head -1 || true)
CORE_IMAGE="${HERMES_QUANT_CORE_IMAGE:-${ENV_CORE_IMAGE:-hermes-quant-core}}"
BRAIN_IMAGE="${HERMES_QUANT_BRAIN_IMAGE:-${ENV_BRAIN_IMAGE:-hermes-quant-brain}}"
DB="cloudquant_e2e"
CORE="e2e-core"
PG_CTR=$("${DC[@]}" ps -q postgres)
BR_CTR=$("${DC[@]}" ps -q bridge || true)
NET=$(docker inspect "$PG_CTR" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
EXEC_NET=""
if [[ -n "$BR_CTR" ]]; then
	EXEC_NET=$(docker inspect "$BR_CTR" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
fi

[[ "${E2E_CONFIRM:-}" == "yes" ]] || {
	echo "e2e-isolated: set E2E_CONFIRM=yes (the shared demo account will trade)" >&2
	exit 1
}
[[ -n "$PASS" ]] || {
	echo "e2e-isolated: POSTGRES_PASSWORD is required" >&2
	exit 1
}

cleanup() {
	docker rm -f "$CORE" >/dev/null 2>&1 || true
	"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c \
		"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB' AND pid <> pg_backend_pid()" >/dev/null 2>&1 || true
	"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null 2>&1 || true
	"${DC[@]}" start core brain >/dev/null 2>&1 || true
	bash scripts/ops/health.sh >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "e2e-isolated: stopping live writers"
"${DC[@]}" stop brain core >/dev/null

"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null
"${DC[@]}" exec -T postgres psql -U "$USER" -d postgres -c "CREATE DATABASE $DB" >/dev/null

docker run -d --rm --name "$CORE" --network "$NET" \
	-e "DATABASE_URL=postgres://$USER:$PASS@postgres:5432/$DB?sslmode=disable" \
	-e BROKER=http -e BRIDGE_URL=http://bridge:8090 \
	-e ACCOUNT_EQUITY=10000 -e ACCOUNT_MODE=hedging \
	-e DEFAULT_PAPER_SLOTS=0 \
	"$CORE_IMAGE" >/dev/null
if [[ -n "$EXEC_NET" && "$EXEC_NET" != "$NET" ]]; then
	docker network connect "$EXEC_NET" "$CORE"
fi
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
"${DC[@]}" exec -T postgres bash -c "pg_dump -U $USER -d ${POSTGRES_DB:-cloudquant} --data-only --table=bars" |
	"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" >/dev/null
# The resolved canonical -> broker symbol map is broker-account specific, so
# carry it over from the operator database as well.
"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" -c "TRUNCATE canonical_symbols" >/dev/null
"${DC[@]}" exec -T postgres bash -c "pg_dump -U $USER -d ${POSTGRES_DB:-cloudquant} --data-only --table=canonical_symbols" |
	"${DC[@]}" exec -T postgres psql -U "$USER" -d "$DB" >/dev/null

export E2E_DB="$DB"
export E2E_CORE_MODE=docker
export E2E_CORE_CTR="$CORE"
export E2E_RUNNER_MODE=docker
export E2E_CORE_INTERNAL="http://$CORE:8080"
export E2E_NET="$NET"
export E2E_RUNNER_IMAGE="$BRAIN_IMAGE"
echo "e2e-isolated: running suite against $DB"
bash scripts/test/e2e.sh
