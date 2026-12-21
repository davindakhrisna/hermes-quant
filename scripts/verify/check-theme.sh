#!/usr/bin/env bash
# The plugin must inherit the active Hermes Webapp theme (shell, mode, accent).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

js="src/dashboard/dashboard/dist/index.js"
css="src/dashboard/dashboard/dist/style.css"
for file in "$js" "$css"; do
	[[ -f "$file" ]] || {
		echo "missing $file" >&2
		exit 1
	}
	if grep -nE "#[0-9a-fA-F]{3,8}([^0-9a-fA-F]|$)|rgba?\(|(^|[^-a-zA-Z])(red|blue|green|black|white|orange|purple)([^-a-zA-Z]|$)" "$file"; then
		echo "FAIL theme: hardcoded colour found in $file" >&2
		exit 1
	fi
done

grep -q "var(--" "$js" || {
	echo "FAIL theme: plugin does not use dashboard CSS variables" >&2
	exit 1
}
grep -q "__HERMES_PLUGIN_SDK__" "$js" || {
	echo "FAIL theme: plugin does not use the SDK" >&2
	exit 1
}

for token in \
	--portal-page-background \
	--portal-surface-card \
	--portal-text-primary \
	--portal-stroke-hairline \
	--portal-text-brand \
	--portal-surface-brand \
	--portal-text-on-brand \
	--portal-surface-brand-card \
	--portal-status-online \
	--portal-text-danger \
	--dt-background \
	--dt-foreground; do
	grep -qE "^[[:space:]]*--q-[a-z0-9-]+:[^;]*var\(${token}[,)]" "$css" || {
		echo "FAIL theme: style.css does not map Hermes token $token" >&2
		exit 1
	}
done

echo "ok  plugin theme-neutral (portal/dt tokens, no palette)"
