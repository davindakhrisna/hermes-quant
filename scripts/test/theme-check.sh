#!/usr/bin/env bash
# Regression tests for the theme guard and dashboard header/panel cleanup.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

for asset in docs/logo.svg docs/screenshots/quant-overview-light.png docs/screenshots/quant-overview-dark.png; do
	[[ -f "$asset" ]] || {
		echo "FAIL dashboard test: missing $asset" >&2
		exit 1
	}
	grep -q "$asset" README.md || {
		echo "FAIL dashboard test: README does not show $asset" >&2
		exit 1
	}
done

css="src/dashboard/dashboard/dist/style.css"
js="src/dashboard/dashboard/dist/index.js"
grep -q '"Quant Control"' "$js" || {
	echo 'FAIL dashboard test: brand title is not Quant Control' >&2
	exit 1
}
if grep -q 'q-brand-mark' "$js" "$css"; then
	echo 'FAIL dashboard test: orphaned brand mark remains' >&2
	exit 1
fi
if awk '/^\.q-gate-panel \{/,/^}/' "$css" | grep -q 'border-left'; then
	echo 'FAIL dashboard test: q-gate-panel still has an accent border-left' >&2
	exit 1
fi

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/scripts/verify" "$root/src/dashboard/dashboard/dist"
cp scripts/verify/check-theme.sh "$root/scripts/verify/check-theme.sh"
cp "$js" "$root/src/dashboard/dashboard/dist/index.js"
cp "$css" "$root/src/dashboard/dashboard/dist/style.css"

bash "$root/scripts/verify/check-theme.sh" >/dev/null

sed -i 's/var(--dt-background,/var(--dt-background-color,/' "$root/src/dashboard/dashboard/dist/style.css"
if bash "$root/scripts/verify/check-theme.sh" >/dev/null 2>&1; then
	echo 'FAIL theme test: prefix-only token reference was accepted' >&2
	exit 1
fi

echo 'ok  dashboard/theme regression checks pass'
