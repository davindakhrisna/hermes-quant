#!/usr/bin/env bash
# Static and runtime security checks for the local stack. Fails loudly instead
# of assuming: missing .env, placeholder secrets, weak topology, unpinned
# images and missing hardening are all errors.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
DC=(docker compose --env-file "$ENV_FILE" --profile hermes)
fail() {
	printf 'security: %s\n' "$*" >&2
	exit 1
}

for cmd in docker jq git; do
	command -v "$cmd" >/dev/null 2>&1 || fail "prerequisite $cmd is not installed"
done
docker compose version >/dev/null 2>&1 || fail "docker compose v2 is not available"
docker info >/dev/null 2>&1 || fail "cannot access the Docker daemon"
[[ -f "$ENV_FILE" ]] || fail "missing $ENV_FILE; copy .env.example to .env and set real secrets"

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

require_secret CUSTOM_USER 1
require_secret PASSWORD 8
require_secret POSTGRES_PASSWORD 8
require_secret CORE_ADMIN_TOKEN 16

pg_pass="$(env_value POSTGRES_PASSWORD)"
core_dsn="$(env_value CORE_DATABASE_URL)"
if [[ -z "$core_dsn" ]]; then
	if [[ "$pg_pass" =~ [:@/?#%] ]]; then
		fail "POSTGRES_PASSWORD contains URL-reserved characters; set CORE_DATABASE_URL with percent-encoded credentials"
	fi
	for key in POSTGRES_USER POSTGRES_DB; do
		value="$(env_value "$key")"
		value="${value:-cloudquant}"
		[[ "$value" =~ ^[A-Za-z0-9_]+$ ]] || fail "$key contains characters that break DATABASE_URL; set CORE_DATABASE_URL"
	done
else
	case "$core_dsn" in
	postgres://* | postgresql://*) ;;
	*) fail "CORE_DATABASE_URL must start with postgres:// or postgresql://" ;;
	esac
fi

tracked=$(git ls-files .env SCRATCHPAD.md 2>/dev/null || true)
[[ -z "$tracked" ]] || fail "secret files are tracked: $tracked"
mode=$(stat -c '%a' "$ENV_FILE")
[[ "$mode" == "600" ]] || fail "$ENV_FILE mode is $mode, expected 600"

while IFS='=' read -r key value; do
	case "$key" in PASSWORD | POSTGRES_PASSWORD | CORE_ADMIN_TOKEN | OPENCODE_CONSOLE_TOKEN) ;; *) continue ;; esac
	[[ -n "${value:-}" && ${#value} -ge 8 ]] || continue
	if git grep -qF -- "$key=$value" -- . ':!vendor' 2>/dev/null; then
		fail "$key value appears in a tracked file"
	fi
done < <(grep -E '^(PASSWORD|POSTGRES_PASSWORD|CORE_ADMIN_TOKEN|OPENCODE_CONSOLE_TOKEN)=' "$ENV_FILE" || true)

config=$("${DC[@]}" config --format json) || fail "compose config failed"

bad_ports=$(jq -r '[.services | to_entries[] | .key as $s | (.value.ports // [])[] | select((.host_ip // "") != "127.0.0.1" and (.host_ip // "") != "::1") | "\($s):\(.host_ip // "?"):\(.published)"] | join(", ")' <<<"$config")
[[ -z "$bad_ports" ]] || fail "non-loopback published port: $bad_ports"
unexpected_ports=$(jq -r '[.services | to_entries[] | select(.key != "mt5-portal" and .key != "hermes") | .key as $s | (.value.ports // [])[] | "\($s):\(.published)"] | join(", ")' <<<"$config")
[[ -z "$unexpected_ports" ]] || fail "unexpected published port: $unexpected_ports"
rpyc_ports=$(jq -r '[.services.mt5.ports // [] | .[] | select(.target == 8001 or .published == "8001")] | length' <<<"$config")
[[ "$rpyc_ports" == "0" ]] || fail "mt5 RPyC port 8001 must not be published"

while IFS= read -r image; do
	[[ -n "$image" ]] || continue
	case "$image" in
	hermes-quant-*) continue ;;
	esac
	if [[ "$image" == *"@sha256:"* ]]; then
		continue
	fi
	if [[ "$image" == *":latest" ]]; then
		fail "image is not pinned: $image"
	fi
	[[ "$image" == *:* ]] || fail "image has no tag: $image"
done < <(jq -r '.services[].image' <<<"$config")

expected_nets="postgres=data
mt5=execution
mt5-portal=control,execution
mt5-manager=control
bridge=control,execution
core=app,control,data
qdrant=app
brain=app,egress
hermes=app,egress
backup=data"
while IFS='=' read -r svc want; do
	got=$(jq -r --arg s "$svc" '.services[$s].networks // {} | keys | join(",")' <<<"$config")
	[[ "$got" == "$want" ]] || fail "network topology for $svc is '$got', expected '$want'"
done <<<"$expected_nets"
jq -e '.networks.control.internal == true and .networks.data.internal == true and .networks.app.internal == true' >/dev/null <<<"$config" ||
	fail "control/data/app networks must be internal"
jq -e '(.networks.execution.internal // false) == false and (.networks.egress.internal // false) == false' >/dev/null <<<"$config" ||
	fail "execution/egress networks must allow egress"

jq -e 'all(.services[]; ((.security_opt // []) | index("no-new-privileges:true")) != null)' >/dev/null <<<"$config" ||
	fail "all services must set no-new-privileges:true"
jq -e 'all(.services[]; (.stop_grace_period // "") != "")' >/dev/null <<<"$config" ||
	fail "all services must set stop_grace_period"
backup_user=$(jq -r '.services.backup.user // ""' <<<"$config")
case "$backup_user" in
"" | root | 0 | 0:*) fail "backup service must run as a non-root user" ;;
esac

for svc in core brain bridge; do
	file="src/$svc/Dockerfile"
	[[ -f "$file" ]] || fail "missing $file"
	user_line=$(grep -E '^USER ' "$file" | tail -n 1 || true)
	[[ -n "$user_line" ]] || fail "$file does not set USER"
	case "${user_line#USER }" in
	"" | root | 0 | 0:*) fail "$file runs as root" ;;
	esac
done

existing=0
for name in postgres mt5 mt5-manager mt5-portal bridge core qdrant brain backup hermes; do
	id=$("${DC[@]}" ps -a -q "$name" 2>/dev/null || true)
	[[ -n "$id" ]] || continue
	existing=$((existing + 1))
	opts=$(docker inspect --format '{{json .HostConfig.SecurityOpt}}' "$id" 2>/dev/null || true)
	[[ "$opts" == *"no-new-privileges:true"* ]] || fail "$name lacks no-new-privileges"
	case "$name" in
	core | brain | bridge | backup | mt5-manager | mt5-portal)
		user=$(docker inspect --format '{{.Config.User}}' "$id" 2>/dev/null || true)
		case "$user" in
		"" | root | 0 | 0:*) fail "$name runs as root" ;;
		esac
		;;
	esac
done
if ((existing == 0)); then
	echo "note: no containers found; runtime checks skipped (static checks passed)"
elif ((existing < 10)); then
	fail "only $existing/10 expected containers exist; start the full stack before the security check"
fi

echo "ok: secrets untracked, loopback only, images pinned, topology isolated, hardening present"
