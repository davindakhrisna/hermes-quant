#!/usr/bin/env bash
# Regression test for scripts/verify/check-theme.sh token matching.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/scripts/verify" "$root/src/dashboard/dashboard/dist"
cp scripts/verify/check-theme.sh "$root/scripts/verify/check-theme.sh"
cp src/dashboard/dashboard/dist/index.js "$root/src/dashboard/dashboard/dist/index.js"
cp src/dashboard/dashboard/dist/style.css "$root/src/dashboard/dashboard/dist/style.css"

bash "$root/scripts/verify/check-theme.sh" >/dev/null

sed -i 's/var(--dt-background,/var(--dt-background-color,/' "$root/src/dashboard/dashboard/dist/style.css"
if bash "$root/scripts/verify/check-theme.sh" >/dev/null 2>&1; then
	echo 'FAIL theme test: prefix-only token reference was accepted' >&2
	exit 1
fi

echo 'ok  check-theme rejects prefix-only token references'
