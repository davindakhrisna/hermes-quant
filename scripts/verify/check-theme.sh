#!/usr/bin/env bash
# The plugin must inherit the dashboard theme, so it may not carry a palette.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

file="src/dashboard/dashboard/dist/index.js"
[[ -f "$file" ]] || { echo "missing $file" >&2; exit 1; }

if grep -nE "#[0-9a-fA-F]{3,8}([^0-9a-fA-F]|$)|rgba?\(|\b(red|blue|green|black|white|orange|purple)\b" "$file"; then
  echo "FAIL theme: hardcoded colour found in $file" >&2
  exit 1
fi

grep -q "var(--" "$file" || { echo "FAIL theme: plugin does not use dashboard CSS variables" >&2; exit 1; }
grep -q "__HERMES_PLUGIN_SDK__" "$file" || { echo "FAIL theme: plugin does not use the SDK" >&2; exit 1; }

echo "ok  plugin theme-neutral (no palette, CSS variables only)"
