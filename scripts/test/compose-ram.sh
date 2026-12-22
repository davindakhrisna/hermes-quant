#!/usr/bin/env bash
# Verify the hermes-quant compose stack does not cap container memory.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

config="$(docker compose --env-file .env.example --profile hermes config --format json)"
python3 -c '
import json
import sys

data = json.load(sys.stdin)
limited = []
for name, svc in data.get("services", {}).items():
    if svc.get("mem_limit") is not None or svc.get("memswap_limit") is not None:
        limited.append(name)
if limited:
    print("FAIL compose memory limits present: " + ", ".join(sorted(limited)), file=sys.stderr)
    sys.exit(1)
print("ok  compose has no memory limits")
' <<<"$config"
