#!/usr/bin/env bash
# Stack-level smoke test for phase 0. Proves the compose definition is valid,
# that missing required env fails loudly, that nothing publishes a public port,
# and that every long-running service answers its liveness endpoint.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$([ -f .env ] && echo .env || echo .env.example)}"

ok() { printf 'ok  %s\n' "$*"; }
fail() {
	printf 'FAIL %s\n' "$*" >&2
	exit 1
}

command -v docker >/dev/null || fail 'docker is not installed'
docker compose version >/dev/null || fail 'docker compose v2 is not available'

docker compose --env-file "$ENV_FILE" config -q && ok "compose config valid"

# Fail-loud: required variables may not silently default to empty.
if docker compose --env-file /dev/null config -q >/dev/null 2>&1; then
	fail 'compose accepted a config with required variables missing'
else
	ok 'missing required env fails loudly'
fi

# Nothing may be reachable from outside this host.
published=$(docker compose --env-file "$ENV_FILE" ps --format json | jq -rs '.[] | .Publishers[]? | select((.PublishedPort // 0) != 0) | "\(.URL // "?"):\(.PublishedPort)"')
if [[ -n "$published" ]]; then
	while IFS= read -r line; do
		[[ "$line" == 127.0.0.1:* || "$line" == ::1:* ]] || fail "port published beyond loopback: $line"
	done <<<"$published"
	ok "only loopback ports published: $(tr "\n" " " <<<"$published")"
else
	ok 'no ports published'
fi

docker compose --env-file "$ENV_FILE" exec -T postgres pg_isready -U "${POSTGRES_USER:-cloudquant}" -d "${POSTGRES_DB:-cloudquant}" >/dev/null
ok 'postgres accepts connections'

docker compose --env-file "$ENV_FILE" exec -T core wget -q -O- http://127.0.0.1:8080/healthz | grep -q '"status":"ok"'
ok 'core /healthz'

docker compose --env-file "$ENV_FILE" exec -T brain python -c \
	"import urllib.request,sys; sys.exit(0 if b'\"status\": \"ok\"' in urllib.request.urlopen('http://127.0.0.1:8081/healthz', timeout=3).read() else 1)"
ok 'brain /healthz'

if docker compose --env-file "$ENV_FILE" ps --status running --services | grep -qx bridge; then
	docker compose --env-file "$ENV_FILE" exec -T bridge python -c \
		"import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8090/healthz', timeout=3).status == 200 else 1)"
	ok 'bridge /healthz'
	ws_json=$(docker compose --env-file "$ENV_FILE" exec -T core curl -sS 'http://127.0.0.1:8080/api/workspace' 2>/dev/null || echo '{}')
	sym=$(jq -r '.symbol // "USTECm"' <<<"$ws_json")
	tf=$(jq -r '.timeframe // "M15"' <<<"$ws_json")
	bars=$(docker compose --env-file "$ENV_FILE" exec -T core curl -sS "http://127.0.0.1:8080/api/bars?symbol=${sym}&timeframe=${tf}&limit=1" | jq '.bars | length')
	[[ "$bars" == "1" ]] || fail "recorder has no bars yet for ${sym}/${tf}"
	ok "recorder has bars (${sym}/${tf})"
fi

# The single-live invariant needs the phase 3 schema; until then it is absent
# by design, not silently skipped.
if docker compose --env-file "$ENV_FILE" exec -T postgres psql -U "${POSTGRES_USER:-cloudquant}" -d "${POSTGRES_DB:-cloudquant}" -tAc "select to_regclass('public.workspaces')" | grep -q workspaces; then
	ok 'workspaces table present'
else
	printf 'note workspaces table not created yet (phase 3)\n'
fi

bash scripts/verify/check-theme.sh
bash scripts/verify/verify-plugin.sh

ok 'verify complete'
