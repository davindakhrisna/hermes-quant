#!/usr/bin/env bash
# Idempotently ensure the quant dashboard and mt5-tools plugins are enabled in
# Hermes's config.yaml on fresh installs. Prints "changed" on stdout if updated.
set -euo pipefail

cfg="${1:-data/hermes/config.yaml}"
wait_secs="${HERMES_CONFIG_WAIT_SECONDS:-45}"

elapsed=0
while [ ! -s "$cfg" ] && [ "$elapsed" -lt "$wait_secs" ]; do
	sleep 1
	elapsed=$((elapsed + 1))
done

if [ ! -s "$cfg" ]; then
	printf 'ensure-hermes-plugins: %s not found after %ss\n' "$cfg" "$wait_secs" >&2
	exit 1
fi

python3 - "$cfg" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
txt = path.read_text(encoding="utf-8")

required = ["mt5-tools", "quant"]
missing = [p for p in required if not re.search(rf"^[ \t]*-[ \t]+{re.escape(p)}[ \t]*$", txt, re.M)]
if not missing:
    sys.exit(0)

if re.search(r"^plugins:[ \t]*$", txt, re.M):
    if re.search(r"^  enabled:[ \t]*$", txt, re.M):
        add = "".join(f"    - {p}\n" for p in missing)
        txt = re.sub(r"(^  enabled:[ \t]*\n)", r"\1" + add, txt, count=1, flags=re.M)
    else:
        add = "  enabled:\n" + "".join(f"    - {p}\n" for p in required) + "  disabled: []\n"
        txt = re.sub(
            r"(^plugins:[ \t]*\n(?:[ \t]+.*\n|#.*\n)*)",
            lambda m: m.group(1) + add,
            txt,
            count=1,
            flags=re.M,
        )
else:
    txt = (
        txt.rstrip("\n")
        + "\n\nplugins:\n  enabled:\n"
        + "".join(f"    - {p}\n" for p in required)
        + "  disabled: []\n"
    )

path.write_text(txt, encoding="utf-8")
print("changed")
PY
