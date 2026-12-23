#!/usr/bin/env bash
# Prepare host directories and prerequisites for a fresh checkout. Run once
# after copying .env.example to .env and setting real secrets.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "bootstrap: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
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

for cmd in docker jq curl flock find date timeout python3; do
	command -v "$cmd" >/dev/null 2>&1 || {
		echo "bootstrap: prerequisite $cmd is not installed" >&2
		exit 1
	}
done
docker compose version >/dev/null 2>&1 || {
	echo "bootstrap: docker compose v2 is not available" >&2
	exit 1
}
docker info >/dev/null 2>&1 || {
	echo "bootstrap: cannot access the Docker daemon; add the operator to the docker group" >&2
	exit 1
}

for key in CUSTOM_USER PASSWORD POSTGRES_PASSWORD CORE_ADMIN_TOKEN; do
	value="$(env_value "$key")"
	if is_placeholder "$value"; then
		echo "bootstrap: $key in $ENV_FILE is missing or still a placeholder" >&2
		exit 1
	fi
done
pg_pass="$(env_value POSTGRES_PASSWORD)"
if [[ "$pg_pass" =~ [:@/?#%] && -z "$(env_value CORE_DATABASE_URL)" ]]; then
	echo "bootstrap: POSTGRES_PASSWORD contains URL-reserved characters; set CORE_DATABASE_URL with percent-encoded credentials" >&2
	exit 1
fi
for key in PASSWORD POSTGRES_PASSWORD; do
	value="$(env_value "$key")"
	if ((${#value} < 8)); then
		echo "bootstrap: $key must be at least 8 characters" >&2
		exit 1
	fi
done
token="$(env_value CORE_ADMIN_TOKEN)"
if ((${#token} < 16)); then
	echo "bootstrap: CORE_ADMIN_TOKEN must be at least 16 characters" >&2
	exit 1
fi

chmod 600 "$ENV_FILE" || {
	echo "bootstrap: cannot chmod 600 $ENV_FILE" >&2
	exit 1
}

OWNER_UID="$(env_value UID)"
OWNER_GID="$(env_value GID)"
OWNER_UID="${OWNER_UID:-1000}"
OWNER_GID="${OWNER_GID:-1000}"
[[ "$OWNER_UID" =~ ^[0-9]+$ && "$OWNER_GID" =~ ^[0-9]+$ ]] || {
	echo "bootstrap: UID and GID must be numeric" >&2
	exit 1
}

for dir in backups config data/hermes; do
	mkdir -p "$dir"
	owner_uid=$(stat -c %u "$dir")
	owner_gid=$(stat -c %g "$dir")
	if [[ "$owner_uid" != "$OWNER_UID" || "$owner_gid" != "$OWNER_GID" ]]; then
		if ! chown "$OWNER_UID:$OWNER_GID" "$dir" 2>/dev/null; then
			echo "bootstrap: cannot chown $dir to $OWNER_UID:$OWNER_GID; run with sudo or set UID/GID to $(id -u):$(id -g)" >&2
			exit 1
		fi
	fi
	chmod u+rwx "$dir"
done

docker compose --env-file "$ENV_FILE" --profile hermes config -q || {
	echo "bootstrap: compose config is invalid" >&2
	exit 1
}

if [[ -s data/hermes/config.yaml ]]; then
	bash scripts/ops/ensure-hermes-plugins.sh
else
	echo "bootstrap: data/hermes/config.yaml not created yet; run scripts/ops/ensure-hermes-plugins.sh after Hermes starts"
fi

echo "bootstrap: host directories ready (backups, config, data/hermes owned by $OWNER_UID:$OWNER_GID)"
echo "bootstrap: next: docker compose --profile hermes up -d --build"
