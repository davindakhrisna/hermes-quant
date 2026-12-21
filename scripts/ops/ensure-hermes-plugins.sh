#!/usr/bin/env bash
# Idempotently ensure the quant dashboard/mt5-tools plugins and Gateway Webapp
# listener are enabled in Hermes's config.yaml. Prints "changed" on stdout if updated.
set -euo pipefail

cfg="${1:-data/hermes/config.yaml}"
wait_secs="${HERMES_CONFIG_WAIT_SECONDS:-45}"
webapp_host="${HERMES_WEBAPP_HOST:-0.0.0.0}"
webapp_port="${HERMES_PORT:-9119}"
webapp_public_url_set=0
webapp_public_url=""
if [ "${HERMES_WEBAPP_PUBLIC_URL+set}" = "set" ]; then
	webapp_public_url_set=1
	webapp_public_url="$HERMES_WEBAPP_PUBLIC_URL"
fi

elapsed=0
while [ ! -s "$cfg" ] && [ "$elapsed" -lt "$wait_secs" ]; do
	sleep 1
	elapsed=$((elapsed + 1))
done

if [ ! -s "$cfg" ]; then
	printf 'ensure-hermes-plugins: %s not found after %ss\n' "$cfg" "$wait_secs" >&2
	exit 1
fi

python3 - "$cfg" "$webapp_host" "$webapp_port" "$webapp_public_url_set" "$webapp_public_url" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
webapp_host = sys.argv[2]
webapp_port = int(sys.argv[3])
public_url_set = sys.argv[4] == "1"
public_url = sys.argv[5]

orig = path.read_text(encoding="utf-8")
txt = orig

required = ["mt5-tools", "quant"]
missing = [p for p in required if not re.search(rf"^[ \t]*-[ \t]+{re.escape(p)}[ \t]*$", txt, re.M)]
if missing:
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

def set_section_field(text: str, section: str, field: str, rendered: str) -> str:
    m = re.search(rf"(^{re.escape(section)}:[ \t]*\n)([\s\S]*?)(?=^\S|\Z)", text, re.M)
    if not m:
        return text.rstrip("\n") + f"\n\n{section}:\n  {field}: {rendered}\n"
    head, body = m.group(1), m.group(2)
    fpat = re.compile(rf"^([ \t]+{re.escape(field)}:[ \t]*).*$", re.M)
    if fpat.search(body):
        new_body = fpat.sub(lambda mm: mm.group(1) + rendered, body, count=1)
    else:
        sep = "" if (not body or body.endswith("\n")) else "\n"
        new_body = body + sep + f"  {field}: {rendered}\n"
    return text[:m.start()] + head + new_body + text[m.end():]

def quote_yaml(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'

txt = set_section_field(txt, "webapp", "enabled", "true")
txt = set_section_field(txt, "webapp", "host", quote_yaml(webapp_host))
txt = set_section_field(txt, "webapp", "port", str(webapp_port))
if public_url_set:
    txt = set_section_field(txt, "webapp", "public_url", quote_yaml(public_url))
elif not re.search(r"^webapp:[ \t]*\n[\s\S]*?^[ \t]+public_url:", txt, re.M):
    txt = set_section_field(txt, "webapp", "public_url", '""')

if txt != orig:
    path.write_text(txt, encoding="utf-8")
    print("changed")
PY

# Install the Webapp desktop plugin as a standalone plugin (no unified-package
# marker) so it is enabled by default and does not wait for an opt-in toggle.
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
plugin_src="$script_dir/src/dashboard/webapp/plugin.js"
if [ -f "$plugin_src" ]; then
	home_dir="$(dirname "$cfg")"
	target_dir="$home_dir/desktop-plugins/quant"
	install -d -m 0755 "$target_dir"
	rm -f "$target_dir/.hermes-package.json" "$target_dir/.hermes-catalog.json"
	install -m 0644 "$plugin_src" "$target_dir/plugin.js"
	chown 1000:1000 "$target_dir" "$target_dir/plugin.js" 2>/dev/null || true
fi
