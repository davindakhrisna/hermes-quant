#!/usr/bin/env bash
# Run the destructive e2e suite but restore the operator's database afterwards.
# The broker account is still the demo account; the live database is snapshotted
# before the run and restored on exit, even when the suite fails.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "e2e-safe: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
[[ "${E2E_CONFIRM:-}" == "yes" ]] || {
	echo "e2e-safe: set E2E_CONFIRM=yes to accept the demo-account trades" >&2
	exit 1
}

dump=$(bash scripts/ops/backup.sh | awk -F'[ ]' '/^backup:/ {print $2; exit}')
[[ -n "${dump:-}" && -s "$dump" ]] || {
	echo "e2e-safe: backup failed" >&2
	exit 1
}
echo "e2e-safe: snapshot $dump"

restore() {
	local rc=$?
	trap - EXIT INT TERM
	echo "e2e-safe: restoring $dump" >&2
	if ! CONFIRM_RESTORE=yes bash scripts/ops/restore-live.sh "$dump" >/dev/null; then
		echo "e2e-safe: restore failed; snapshot remains at $dump" >&2
		rc=1
	fi
	bash scripts/ops/health.sh >/dev/null 2>&1 || true
	exit "$rc"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p backups
log="backups/e2e-$(date -u +%Y%m%dT%H%M%SZ).log"
echo "e2e-safe: log $log"
bash scripts/test/e2e.sh 2>&1 | tee "$log"
