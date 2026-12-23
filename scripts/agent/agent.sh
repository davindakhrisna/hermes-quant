#!/usr/bin/env bash
# One-shot agent query. Runs as the hermes runtime user with the same HOME the
# gateway uses; running as root makes the CLI look in /root and fail to connect.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "agent: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
PROMPT="${1:-Reply with exactly: OK}"

exec timeout 200 docker compose --env-file "$ENV_FILE" --profile hermes exec -T -u hermes -e HOME=/opt/data hermes \
	timeout 180 hermes -z "$PROMPT"
