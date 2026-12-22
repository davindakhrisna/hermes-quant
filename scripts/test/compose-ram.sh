#!/usr/bin/env bash
# Verify the hermes-quant compose stack has the intended 4 GiB total RAM budget.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

config="$(docker compose --env-file .env.example --profile hermes config --format json)"
total="$(python3 -c '
import json
import sys

data = json.load(sys.stdin)
print(sum(int(svc.get("mem_limit", 0)) for svc in data.get("services", {}).values()))
' <<<"$config")"

expected=4294967296
if [[ "$total" != "$expected" ]]; then
	printf 'FAIL compose ram: total mem_limit=%s expected=%s\n' "$total" "$expected" >&2
	exit 1
fi
echo "ok  compose ram budget 4 GiB"
