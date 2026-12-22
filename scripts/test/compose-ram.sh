#!/usr/bin/env bash
# Verify every profile's services have bounded memory sized to fit the host.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

config="$(docker compose --env-file .env.example --profile '*' config --format json)"
python3 -c '
import json
import re
import sys

UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


def parse_bytes(value):
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower()
    if re.fullmatch(r"[0-9]+", text):
        return int(text)
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?)i?b?", text)
    if not match:
        raise ValueError(f"unrecognized byte size {value!r}")
    return int(float(match.group(1)) * UNITS[match.group(2)])


data = json.load(sys.stdin)
services = data.get("services", {})
if not services:
    print("FAIL compose config has no services", file=sys.stderr)
    sys.exit(1)

total_mem = 0
total_swap = 0
missing = []
deploy_limits = []
for name, svc in sorted(services.items()):
    deploy_memory = (
        ((svc.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    ).get("memory")
    if deploy_memory is not None:
        deploy_limits.append(name)
    mem = parse_bytes(svc.get("mem_limit"))
    swap = parse_bytes(svc.get("memswap_limit"))
    if mem <= 0 or swap <= 0 or swap < mem:
        missing.append(name)
        continue
    total_mem += mem
    total_swap += swap

if deploy_limits:
    print(
        "FAIL compose deploy.resources.limits.memory present on: "
        + ", ".join(deploy_limits),
        file=sys.stderr,
    )
    sys.exit(1)
if missing:
    print(
        "FAIL compose services need bounded mem_limit <= memswap_limit: "
        + ", ".join(missing),
        file=sys.stderr,
    )
    sys.exit(1)

max_mem = 12 * 1024**3
max_swap = 14 * 1024**3
if total_mem > max_mem or total_swap > max_swap:
    print(
        f"FAIL compose memory budget exceeds host safety ceiling: "
        f"mem={total_mem / 1024**3:.1f} GiB (max 12.0), "
        f"swap_limit={total_swap / 1024**3:.1f} GiB (max 14.0)",
        file=sys.stderr,
    )
    sys.exit(1)

print(
    f"ok  compose memory limits: {len(services)} services, "
    f"mem={total_mem / 1024**3:.1f} GiB, swap_limit={total_swap / 1024**3:.1f} GiB"
)
' <<<"$config"
