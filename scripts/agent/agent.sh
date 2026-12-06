#!/usr/bin/env bash
# One-shot agent query. Runs as the hermes runtime user with the same HOME the
# gateway uses; running as root makes the CLI look in /root and fail to connect.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
PROMPT="${1:-Reply with exactly: OK}"

exec docker compose --env-file "$ENV_FILE" exec -T -u hermes -e HOME=/opt/data hermes \
  timeout 180 hermes -z "$PROMPT"
