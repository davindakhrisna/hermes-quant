#!/usr/bin/env bash
# Stack-level smoke test. Proves the compose definition is valid, that missing
# required env fails loudly, that nothing publishes a public port, and that
# every long-running service answers its liveness endpoint.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
DC=(docker compose --env-file "$ENV_FILE" --profile hermes)

ok() { printf 'ok  %s\n' "$*"; }
fail() {
	printf 'FAIL %s\n' "$*" >&2
	exit 1
}
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
is_placeholder() {
	local value="${1,,}"
	case "$value" in
	"" | change-me* | *change-me* | securepassword | username | password | secret | example | replace_me | generate-a-long-random-hex-token)
		return 0
		;;
	esac
	return 1
}
require_secret() {
	local key="$1" min="$2" value
	value="$(env_value "$key")"
	[[ -n "$value" ]] || fail "$key is missing in $ENV_FILE"
	if is_placeholder "$value"; then
		fail "$key is still a placeholder in $ENV_FILE"
	fi
	((${#value} >= min)) || fail "$key must be at least $min characters"
}

for cmd in docker jq timeout; do
	command -v "$cmd" >/dev/null 2>&1 || fail "prerequisite $cmd is not installed"
done
docker compose version >/dev/null || fail 'docker compose v2 is not available'
[[ -f "$ENV_FILE" ]] || fail "missing $ENV_FILE; copy .env.example to .env and set real secrets"
require_secret CUSTOM_USER 1
require_secret PASSWORD 8
require_secret POSTGRES_PASSWORD 8
require_secret CORE_ADMIN_TOKEN 16

docker compose --env-file "$ENV_FILE" --profile hermes config -q && ok "compose config valid"

# Fail-loud: required variables may not silently default to empty.
if env -u CUSTOM_USER -u PASSWORD -u POSTGRES_PASSWORD -u CORE_ADMIN_TOKEN docker compose --env-file /dev/null --profile hermes config -q >/dev/null 2>&1; then
	fail 'compose accepted a config with required variables missing'
else
	ok 'missing required env fails loudly'
fi

config=$("${DC[@]}" config --format json)
bad_ports=$(jq -r '[.services | to_entries[] | .key as $s | (.value.ports // [])[] | select((.host_ip // "") != "127.0.0.1" and (.host_ip // "") != "::1") | "\($s):\(.host_ip // "?"):\(.published)"] | join(", ")' <<<"$config")
[[ -z "$bad_ports" ]] || fail "port published beyond loopback: $bad_ports"
published=$(jq -r '[.services | to_entries[] | .key as $s | (.value.ports // [])[] | "\($s):\(.host_ip // "?"):\(.published)"] | join(" ")' <<<"$config")
if [[ -n "$published" ]]; then
	ok "only loopback ports published: $published"
else
	ok 'no ports published'
fi

for name in postgres mt5 mt5-manager mt5-portal bridge core qdrant brain backup hermes; do
	id=$("${DC[@]}" ps -a -q "$name" 2>/dev/null || true)
	[[ -n "$id" ]] || fail "service $name is not created"
	state=$(timeout 15 docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || true)
	case "$state" in
	healthy | running) ;;
	*) fail "service $name is ${state:-unknown}" ;;
	esac
done
ok 'all 10 services healthy'

timeout 15 "${DC[@]}" exec -T postgres sh -c "pg_isready -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\"" >/dev/null
ok 'postgres accepts connections'

timeout 15 "${DC[@]}" exec -T core wget -q -O- http://127.0.0.1:8080/healthz | grep -q '"status":"ok"'
ok 'core /healthz'

timeout 15 "${DC[@]}" exec -T brain python -c \
	"import urllib.request,sys; sys.exit(0 if b'\"status\": \"ok\"' in urllib.request.urlopen('http://127.0.0.1:8081/healthz', timeout=3).read() else 1)"
ok 'brain /healthz'

timeout 15 "${DC[@]}" exec -T bridge python -c \
	"import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8090/healthz', timeout=3).status == 200 else 1)"
ok 'bridge /healthz'

timeout 15 "${DC[@]}" exec -T mt5-portal wget -q -O- http://127.0.0.1:3000/healthz | grep -q '"status":"ok"'
ok 'mt5-portal /healthz'

timeout 15 "${DC[@]}" exec -T mt5-manager wget -q -O- http://127.0.0.1:8095/healthz | grep -q '"status":"ok"'
ok 'mt5-manager /healthz'

ws_resp=$(timeout 15 "${DC[@]}" exec -T core curl -sS --max-time 5 --write-out $'\n%{http_code}' http://127.0.0.1:8080/api/workspace) ||
	fail 'core /api/workspace unreachable'
ws_code="${ws_resp##*$'\n'}"
ws_json="${ws_resp%$'\n'*}"
if [[ "$ws_code" == "404" ]]; then
	ok 'no live workspace yet; skipping bar freshness'
else
	[[ "$ws_code" == "200" ]] || fail "core /api/workspace returned HTTP $ws_code"
	jq -e 'type == "object" and (.symbol | type == "string") and (.symbol | length > 0) and (.timeframe | type == "string") and (.timeframe | length > 0)' >/dev/null <<<"$ws_json" ||
		fail 'core /api/workspace returned an invalid payload'
	sym=$(jq -r '.symbol' <<<"$ws_json")
	tf=$(jq -r '.timeframe' <<<"$ws_json")
	bars=$(timeout 15 "${DC[@]}" exec -T core curl -fsS --max-time 5 --get \
		--data-urlencode "symbol=$sym" --data-urlencode "timeframe=$tf" --data-urlencode "limit=1" \
		http://127.0.0.1:8080/api/bars | jq '.bars | length')
	[[ "$bars" == "1" ]] || fail "recorder has no bars yet for ${sym}/${tf}"
	ok "recorder has bars (${sym}/${tf})"
fi

tables=$(timeout 15 "${DC[@]}" exec -T postgres sh -c \
	"psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"select to_regclass('public.workspaces')\"" | tr -d '[:space:]')
[[ "$tables" == "workspaces" ]] || fail 'workspaces table missing'
ok 'workspaces table present'

bash scripts/verify/check-theme.sh
bash scripts/verify/verify-plugin.sh

ok 'verify complete'
