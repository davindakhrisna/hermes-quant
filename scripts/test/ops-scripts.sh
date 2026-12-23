#!/usr/bin/env bash
# Offline regression tests for ops health, backup loop, and backup healthcheck.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

TMP_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/hermes-quant-ops-test.XXXXXX")
trap 'rm -rf "$TMP_ROOT"' EXIT
HEALTH_BIN="$TMP_ROOT/health-bin"
BACKUP_BIN="$TMP_ROOT/backup-bin"
mkdir -p "$HEALTH_BIN" "$BACKUP_BIN"
REAL_DATE=$(command -v date)
: >"$TMP_ROOT/empty.env"

fail() {
	printf 'FAIL %s\n' "$*" >&2
	exit 1
}

pass() {
	printf 'ok  %s\n' "$*"
}

sed "s|@REAL_DATE@|$REAL_DATE|g" >"$HEALTH_BIN/date" <<'SH'
#!/bin/sh
if [ -z "${FAKE_NOW:-}" ]; then
	exec @REAL_DATE@ "$@"
fi
case "$*" in
*+%s*) printf '%s\n' "$FAKE_NOW" ;;
*+%u*) @REAL_DATE@ -u -d "@$FAKE_NOW" +%u ;;
*+%F*) @REAL_DATE@ -u -d "@$FAKE_NOW" +%F ;;
*) exec @REAL_DATE@ "$@" ;;
esac
SH
chmod +x "$HEALTH_BIN/date"

cat >"$HEALTH_BIN/docker" <<'SH'
#!/bin/sh
case "$*" in
*" compose version"* | *" version"*) exit 0 ;;
*"ps -a -q"*) echo fake-container; exit 0 ;;
esac
if [ "${1:-}" = "inspect" ]; then
	echo healthy
	exit 0
fi
case "$*" in
*"/api/metrics"*)
	printf '{"db_connections":3,"halted":false}\n'
	exit 0
	;;
*"/api/workspace"*)
	printf '{"symbol":"XAUUSDm","timeframe":"%s","session_start_utc":"%s","session_end_utc":"%s","paused":false}\n%s\n' \
		"${FAKE_TF:-M15}" "${FAKE_SESSION_START:-00:00}" "${FAKE_SESSION_END:-23:59}" "${FAKE_WS_HTTP:-200}"
	exit 0
	;;
*"/api/bars"*)
	case "$*" in
	*"limit=1"*) printf '{"bars":[{"ts":%s}]}\n' "$FAKE_LAST_BAR" ;;
	*) cat "$FAKE_HISTORY" ;;
	esac
	exit 0
	;;
esac
exit 1
SH
chmod +x "$HEALTH_BIN/docker"

ts() {
	"$REAL_DATE" -u -d "$1" +%s
}

write_history() {
	local file="$1" ts_value
	shift
	local first=1
	printf '{"bars":[' >"$file"
	for ts_value in "$@"; do
		if ((first == 0)); then printf ',' >>"$file"; fi
		printf '{"ts":%s}' "$ts_value" >>"$file"
		first=0
	done
	printf ']}\n' >>"$file"
}

run_health() {
	local desc="$1" now="$2" last_bar="$3" history="$4" expected="$5" needle="$6"
	local tf="${7:-M15}" sess_start="${8:-00:00}" sess_end="${9:-23:59}"
	local http="${10:-200}"
	local out rc
	set +e
	out=$(PATH="$HEALTH_BIN:$PATH" ENV_FILE="$TMP_ROOT/empty.env" \
		FAKE_NOW="$now" FAKE_LAST_BAR="$last_bar" FAKE_HISTORY="$history" \
		FAKE_TF="$tf" FAKE_SESSION_START="$sess_start" FAKE_SESSION_END="$sess_end" \
		FAKE_WS_HTTP="$http" bash scripts/ops/health.sh 2>&1)
	rc=$?
	set -e
	if [[ "$expected" == "ok" ]]; then
		((rc == 0)) || fail "$desc: expected healthy, got rc=$rc: $out"
	else
		((rc != 0)) || fail "$desc: expected unhealthy, got: $out"
	fi
	[[ "$out" == *"$needle"* ]] || fail "$desc: output missing '$needle': $out"
	pass "$desc"
}

W_HIST="$TMP_ROOT/winter-history.json"
write_history "$W_HIST" \
	"$(ts 2026-12-06T22:00:00Z)" "$(ts 2026-12-13T22:00:00Z)" \
	"$(ts 2026-12-20T22:00:00Z)" "$(ts 2026-12-20T22:15:00Z)" \
	"$(ts 2026-12-11T20:45:00Z)" "$(ts 2026-12-18T21:00:00Z)"
run_health "health winter Sunday open fresh" \
	"$(ts 2026-12-20T22:30:00Z)" "$(ts 2026-12-20T22:15:00Z)" "$W_HIST" ok "last bar"
run_health "health winter Sunday open dead feed" \
	"$(ts 2026-12-20T22:30:00Z)" "$(ts 2026-12-18T21:00:00Z)" "$W_HIST" fail "bar_stale"
run_health "health winter Sunday before open" \
	"$(ts 2026-12-20T21:30:00Z)" "$(ts 2026-12-18T21:00:00Z)" "$W_HIST" ok "before Sunday open"

S_HIST="$TMP_ROOT/summer-history.json"
write_history "$S_HIST" \
	"$(ts 2026-07-05T21:00:00Z)" "$(ts 2026-07-12T21:00:00Z)" \
	"$(ts 2026-07-19T21:00:00Z)" "$(ts 2026-07-19T21:15:00Z)" \
	"$(ts 2026-07-10T20:45:00Z)" "$(ts 2026-07-17T20:45:00Z)"
run_health "health summer Sunday open grace" \
	"$(ts 2026-07-19T21:10:00Z)" "$(ts 2026-07-17T20:45:00Z)" "$S_HIST" ok "Sunday opening grace"
run_health "health summer Sunday open dead feed" \
	"$(ts 2026-07-19T21:45:00Z)" "$(ts 2026-07-17T20:45:00Z)" "$S_HIST" fail "bar_stale"

H1_HIST="$TMP_ROOT/h1-history.json"
write_history "$H1_HIST" \
	"$(ts 2026-12-13T22:00:00Z)" "$(ts 2026-12-20T22:00:00Z)" \
	"$(ts 2026-12-11T21:00:00Z)" "$(ts 2026-12-18T21:00:00Z)"
run_health "health Sunday after grace dead feed" \
	"$(ts 2026-12-20T23:30:00Z)" "$(ts 2026-12-18T22:00:00Z)" "$H1_HIST" fail "bar_stale" H1
run_health "health Sunday outside session" \
	"$(ts 2026-12-20T23:30:00Z)" "$(ts 2026-12-18T22:00:00Z)" "$H1_HIST" ok "outside session" H1 00:00 12:00
run_health "health H1 Friday before close" \
	"$(ts 2026-12-18T21:30:00Z)" "$(ts 2026-12-18T21:00:00Z)" "$H1_HIST" ok "last bar" H1

D1_HIST="$TMP_ROOT/d1-history.json"
write_history "$D1_HIST" \
	"$(ts 2026-12-11T00:00:00Z)" "$(ts 2026-12-14T00:00:00Z)" \
	"$(ts 2026-12-15T00:00:00Z)" "$(ts 2026-12-16T00:00:00Z)" \
	"$(ts 2026-12-17T00:00:00Z)" "$(ts 2026-12-18T00:00:00Z)"
run_health "health D1 Friday bar at midnight" \
	"$(ts 2026-12-18T23:00:00Z)" "$(ts 2026-12-18T00:00:00Z)" "$D1_HIST" ok "last bar" D1

run_health "health no live workspace" \
	"$(ts 2026-12-20T22:30:00Z)" "$(ts 2026-12-20T22:15:00Z)" "$W_HIST" ok "no live workspace" M15 00:00 23:59 404

cat >"$BACKUP_BIN/pg_dump" <<'SH'
#!/bin/sh
if [ "${FAKE_PG_FAIL:-0}" = "1" ]; then
	exit 1
fi
if [ "${FAKE_PG_HANG:-0}" = "1" ]; then
	sleep 30
fi
printf 'CREATE TABLE t(id int);\n'
SH
chmod +x "$BACKUP_BIN/pg_dump"

BACKUP_OK="$TMP_ROOT/backup-ok"
mkdir -p "$BACKUP_OK"
PATH="$BACKUP_BIN:$PATH" BACKUP_DIR="$BACKUP_OK" BACKUP_ONCE=1 bash scripts/ops/backup-loop.sh >/dev/null
ls "$BACKUP_OK"/hermes-quant-*.sql.gz >/dev/null || fail "backup success did not write dump"
[[ ! -e "$BACKUP_OK/.backup-in-progress" && ! -e "$BACKUP_OK/.backup-failed" ]] ||
	fail "backup success left markers behind"
BACKUP_DIR="$BACKUP_OK" bash scripts/ops/backup-healthcheck.sh ||
	fail "backup healthcheck rejected fresh dump"
pass "backup once writes verified dump"

BACKUP_FAIL="$TMP_ROOT/backup-fail"
mkdir -p "$BACKUP_FAIL"
set +e
PATH="$BACKUP_BIN:$PATH" FAKE_PG_FAIL=1 BACKUP_DIR="$BACKUP_FAIL" BACKUP_ONCE=1 \
	BACKUP_MAX_RETRIES=1 bash scripts/ops/backup-loop.sh >/dev/null 2>&1
rc=$?
set -e
((rc != 0)) || fail "failing backup loop exited zero"
[[ -e "$BACKUP_FAIL/.backup-failed" && ! -e "$BACKUP_FAIL/.backup-in-progress" ]] ||
	fail "failing backup loop marker state wrong"
if BACKUP_DIR="$BACKUP_FAIL" bash scripts/ops/backup-healthcheck.sh >/dev/null 2>&1; then
	fail "backup healthcheck accepted failed dump marker"
fi
pass "backup failure records fail marker and fails healthcheck"

BACKUP_HANG="$TMP_ROOT/backup-hang"
mkdir -p "$BACKUP_HANG"
set +e
PATH="$BACKUP_BIN:$PATH" FAKE_PG_HANG=1 BACKUP_DUMP_TIMEOUT=1 BACKUP_DIR="$BACKUP_HANG" \
	BACKUP_ONCE=1 BACKUP_MAX_RETRIES=1 timeout 10 bash scripts/ops/backup-loop.sh >/dev/null 2>&1
rc=$?
set -e
((rc != 0)) || fail "hung pg_dump was not bounded by BACKUP_DUMP_TIMEOUT"
[[ -e "$BACKUP_HANG/.backup-failed" && ! -e "$BACKUP_HANG/.backup-in-progress" ]] ||
	fail "hung pg_dump left marker state wrong"
pass "backup timeout kills hung pg_dump"

BACKUP_MARKERS="$TMP_ROOT/backup-markers"
mkdir -p "$BACKUP_MARKERS"
printf 'x' >"$BACKUP_MARKERS/hermes-quant-20260101T000000Z.sql.gz"
touch "$BACKUP_MARKERS/.backup-failed" "$BACKUP_MARKERS/.backup-in-progress"
BACKUP_DIR="$BACKUP_MARKERS" bash scripts/ops/backup-healthcheck.sh ||
	fail "fresh in-progress marker should override previous fail marker"
touch -d '3 hours ago' "$BACKUP_MARKERS/.backup-in-progress"
if BACKUP_DIR="$BACKUP_MARKERS" bash scripts/ops/backup-healthcheck.sh >/dev/null 2>&1; then
	fail "stale in-progress marker must not suppress failed dump"
fi
rm -f "$BACKUP_MARKERS/.backup-failed"
BACKUP_DIR="$BACKUP_MARKERS" bash scripts/ops/backup-healthcheck.sh ||
	fail "stale in-progress marker must still allow fresh dump health"
pass "backup healthcheck bounds in-progress marker"

printf 'ops script tests passed\n'
