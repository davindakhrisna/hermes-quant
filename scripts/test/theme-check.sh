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
grep -Fq '"Quant Control"' "$js" || {
	echo 'FAIL dashboard test: brand title is not Quant Control' >&2
	exit 1
}
if grep -Fq 'Trading control room' "$js"; then
	echo 'FAIL dashboard test: old brand title remains' >&2
	exit 1
fi
if grep -q 'q-brand-mark' "$js" "$css"; then
	echo 'FAIL dashboard test: orphaned brand mark remains' >&2
	exit 1
fi
python3 - "$css" <<'PY'
import re
import sys

css = re.sub(
    r"/\*.*?\*/",
    "",
    open(sys.argv[1], encoding="utf-8").read(),
    flags=re.S,
)
for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
    if re.search(r"\.q-gate-panel(?![\w-])", selector) and re.search(
        r"border-left(?:-color|-width|-style)?\s*:", body
    ):
        raise SystemExit("FAIL dashboard test: q-gate-panel still has border-left")

def bounded_height(body):
    match = re.search(r"max-height\s*:\s*([^;]+)", body)
    if not match:
        return False
    value = match.group(1).strip().lower()
    if value == "none":
        return False
    length = re.fullmatch(r"(-?[0-9]+(?:\.[0-9]+)?)\s*(?:px|rem|em|vh|%)?", value)
    return bool(length and float(length.group(1)) > 0)


scroll_ok = False
list_ok = False
sticky_ok = False
for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
    if re.search(r"\.q-scroll(?![\w-])", selector):
        if bounded_height(body) and re.search(r"overflow-y\s*:\s*auto", body):
            scroll_ok = True
        if (
            re.search(r"\.q-scroll(?![\w-])[^{}]*\bth\b", selector)
            and re.search(r"position\s*:\s*sticky", body)
            and re.search(r"(?:^|;)\s*top\s*:\s*0(?:px|rem|em)?\s*(?:;|$)", body)
        ):
            sticky_ok = True
    if (
        re.search(r"\.q-list(?![\w-])", selector)
        and bounded_height(body)
        and re.search(r"overflow-y\s*:\s*auto", body)
    ):
        list_ok = True
if not scroll_ok:
    raise SystemExit("FAIL dashboard test: q-scroll lacks bounded vertical scrolling")
if not sticky_ok:
    raise SystemExit("FAIL dashboard test: q-scroll table header is not sticky at top: 0")
if not list_ok:
    raise SystemExit("FAIL dashboard test: q-list lacks bounded vertical scrolling")
PY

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
