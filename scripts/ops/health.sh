#!/usr/bin/env bash
# Operations probe: every container healthy, the control plane answering, the
# live workspace feed fresh. Exits non-zero with a stable reason code so a cron
# job or watchdog can act on it. Read-only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
DC=(docker compose --env-file "$ENV_FILE" --profile hermes)
EXPECTED_SERVICES="${EXPECTED_SERVICES:-postgres mt5 mt5-manager mt5-portal bridge core qdrant brain backup hermes}"
TIMEOUT="${HEALTH_TIMEOUT:-15}"
MAX_BAR_AGE="${MAX_BAR_AGE:-}"

fail() {
	printf 'unhealthy: %s\n' "$*" >&2
	exit 1
}

for cmd in docker jq timeout date; do
	command -v "$cmd" >/dev/null 2>&1 || fail "prerequisite: $cmd is not installed"
done
docker compose version >/dev/null 2>&1 || fail "prerequisite: docker compose v2 is not available"
[[ -f "$ENV_FILE" ]] || fail "env: missing $ENV_FILE; copy .env.example to .env and set real secrets"
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
[[ -n "$MAX_BAR_AGE" ]] || MAX_BAR_AGE="$(env_value MAX_BAR_AGE)"
[[ -n "${MARKET_HOLIDAYS:-}" ]] || MARKET_HOLIDAYS="$(env_value MARKET_HOLIDAYS)"
[[ -n "${MARKET_MONDAY_OPEN_UTC:-}" ]] || MARKET_MONDAY_OPEN_UTC="$(env_value MARKET_MONDAY_OPEN_UTC)"
[[ -n "${MARKET_FRIDAY_CLOSE_UTC:-}" ]] || MARKET_FRIDAY_CLOSE_UTC="$(env_value MARKET_FRIDAY_CLOSE_UTC)"
[[ -n "${MARKET_SUNDAY_OPEN_UTC:-}" ]] || MARKET_SUNDAY_OPEN_UTC="$(env_value MARKET_SUNDAY_OPEN_UTC)"

service_count=0
for name in $EXPECTED_SERVICES; do
	id=$(timeout "$TIMEOUT" "${DC[@]}" ps -a -q "$name" 2>/dev/null || true)
	[[ -n "$id" ]] || fail "service_down: $name container missing"
	state=$(timeout "$TIMEOUT" docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || true)
	case "$state" in
	healthy | running) ;;
	*) fail "service_unhealthy: $name is ${state:-unknown}" ;;
	esac
	service_count=$((service_count + 1))
done

metrics=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 http://127.0.0.1:8080/api/metrics 2>/dev/null) ||
	fail "core_metrics: unreachable"
jq -e . >/dev/null <<<"$metrics" || fail "core_metrics: not JSON"

ws_resp=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -sS --max-time 5 --write-out $'\n%{http_code}' http://127.0.0.1:8080/api/workspace 2>/dev/null) ||
	fail "workspace: unreachable"
ws_code="${ws_resp##*$'\n'}"
ws_json="${ws_resp%$'\n'*}"
if [[ "$ws_code" == "404" ]]; then
	echo "warning: no live workspace yet; skipping live bar freshness" >&2
	echo "ok: ${service_count} services, core metrics reachable, no live workspace"
	exit 0
fi
[[ "$ws_code" == "200" ]] || fail "workspace: HTTP $ws_code"
jq -e 'type == "object" and (.symbol | type == "string") and (.symbol | length > 0) and (.timeframe | type == "string") and (.timeframe | length > 0)' >/dev/null <<<"$ws_json" ||
	fail "workspace: invalid response"
sym=$(jq -r '.symbol' <<<"$ws_json")
tf=$(jq -r '.timeframe' <<<"$ws_json")
sess_start=$(jq -r '.session_start_utc // ""' <<<"$ws_json")
sess_end=$(jq -r '.session_end_utc // ""' <<<"$ws_json")
paused=$(jq -r '.paused // false' <<<"$ws_json")

bars_json=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 --get \
	--data-urlencode "symbol=$sym" --data-urlencode "timeframe=$tf" --data-urlencode "limit=1" \
	http://127.0.0.1:8080/api/bars 2>/dev/null) || fail "bars: unreachable"
last_bar=$(jq -r '.bars[-1].ts // empty' <<<"$bars_json" 2>/dev/null || true)
[[ "$last_bar" =~ ^[0-9]+$ ]] || fail "bars_missing: no bars for $sym/$tf"

if [[ -z "$MAX_BAR_AGE" ]]; then
	case "$tf" in
	M1) MAX_BAR_AGE=600 ;;
	M5) MAX_BAR_AGE=900 ;;
	M15) MAX_BAR_AGE=2400 ;;
	M30) MAX_BAR_AGE=4200 ;;
	H1) MAX_BAR_AGE=8100 ;;
	H4) MAX_BAR_AGE=30000 ;;
	D1) MAX_BAR_AGE=180000 ;;
	W1) MAX_BAR_AGE=900000 ;;
	*) fail "timeframe: unsupported $tf" ;;
	esac
fi
[[ "$MAX_BAR_AGE" =~ ^[0-9]+$ ]] || fail "config: MAX_BAR_AGE must be an integer"

now=$(date -u +%s)
age=$((now - last_bar))
if ((age < -300)); then
	fail "bar_timestamp: last bar is in the future (${age}s)"
fi
if ((age < 0)); then
	age=0
fi

parse_hhmm() {
	local value="$1" hour minute
	[[ "$value" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || return 1
	hour="${value%%:*}"
	minute="${value##*:}"
	echo $((10#$hour * 60 + 10#$minute))
}

[[ -n "$sess_start" && -n "$sess_end" ]] || fail "workspace: missing session window"
start_min=$(parse_hhmm "$sess_start") || fail "workspace: invalid session_start_utc '$sess_start'"
end_min=$(parse_hhmm "$sess_end") || fail "workspace: invalid session_end_utc '$sess_end'"
now_min=$(((now % 86400) / 60))
dow=$(date -u +%u)

in_session=0
if ((start_min == end_min)); then
	in_session=1
elif ((start_min < end_min)); then
	if ((now_min >= start_min && now_min < end_min)); then in_session=1; fi
else
	if ((now_min >= start_min || now_min < end_min)); then in_session=1; fi
fi

today=$(date -u +%F)
case "$tf" in
M1)
	bar_interval=1
	history_limit=20000
	;;
M5)
	bar_interval=5
	history_limit=5000
	;;
M15)
	bar_interval=15
	history_limit=5000
	;;
M30)
	bar_interval=30
	history_limit=5000
	;;
H1)
	bar_interval=60
	history_limit=5000
	;;
H4)
	bar_interval=240
	history_limit=5000
	;;
D1)
	bar_interval=1440
	history_limit=5000
	;;
W1)
	bar_interval=10080
	history_limit=5000
	;;
*)
	bar_interval=15
	history_limit=5000
	;;
esac
history_json=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 --get \
	--data-urlencode "symbol=$sym" --data-urlencode "timeframe=$tf" --data-urlencode "limit=$history_limit" \
	http://127.0.0.1:8080/api/bars 2>/dev/null) || fail "bars_history: unreachable"
history_stats=$(jq -r --arg today "$today" --argjson interval "$bar_interval" '
	[.bars[] | {
		ts: .ts,
		day: (.ts | strftime("%F")),
		weekday: (.ts | strftime("%u") | tonumber),
		minute: (((.ts | strftime("%H") | tonumber) * 60) + (.ts | strftime("%M") | tonumber))
	}] as $bars
	| ($bars | map(select(.weekday == 7))) as $sundays
	| ($bars | map(select(.weekday == 5 and .day < $today))) as $fridays
	| ($bars | map(select(.weekday == 1 and .day < $today))) as $mondays
	| {
		count: ($bars | length),
		saturday: (($bars | map(select(.weekday == 6)) | length) > 0),
		sunday_open: (
			if ($sundays | length) == 0 then null
			else
				($sundays | max_by(.ts).day) as $day
				| ($sundays | map(select(.day == $day)) | map(.minute) | min)
			end
		),
		friday_close: (
			if ($fridays | length) == 0 then null
			else
				($fridays | max_by(.ts).day) as $day
				| ($fridays | map(select(.day == $day)) | map(((.minute + $interval) | if . > 1440 then 1440 else . end)) | max)
			end
		),
		monday_open: (
			if ($mondays | length) == 0 then null
			else
				($mondays | max_by(.ts).day) as $day
				| ($mondays | map(select(.day == $day)) | map(.minute) | min)
			end
		)
	}
' <<<"$history_json" 2>/dev/null) || fail "bars_history: invalid response"
bars_count=$(jq -r '.count' <<<"$history_stats")
[[ "$bars_count" =~ ^[0-9]+$ ]] || fail "bars_history: invalid count"
((bars_count > 0)) || fail "bars_history: no bars for $sym/$tf"
saturday_open=$(jq -r '.saturday' <<<"$history_stats")
case "$saturday_open" in
true | false) ;;
*) fail "bars_history: invalid Saturday flag" ;;
esac
sunday_open=$(jq -r '.sunday_open // empty' <<<"$history_stats")
friday_close=$(jq -r '.friday_close // empty' <<<"$history_stats")
monday_open_hist=$(jq -r '.monday_open // empty' <<<"$history_stats")
if [[ -n "$sunday_open" ]] && ! [[ "$sunday_open" =~ ^[0-9]+$ && "$sunday_open" -lt 1440 ]]; then
	fail "bars_history: invalid Sunday open minute '$sunday_open'"
fi
if [[ -n "$friday_close" ]] && ! [[ "$friday_close" =~ ^[0-9]+$ && "$friday_close" -le 1440 ]]; then
	fail "bars_history: invalid Friday close minute '$friday_close'"
fi
if [[ -n "$monday_open_hist" ]] && ! [[ "$monday_open_hist" =~ ^[0-9]+$ && "$monday_open_hist" -lt 1440 ]]; then
	fail "bars_history: invalid Monday open minute '$monday_open_hist'"
fi
if [[ -n "${MARKET_SUNDAY_OPEN_UTC:-}" ]]; then
	sunday_open=$(parse_hhmm "$MARKET_SUNDAY_OPEN_UTC") || fail "config: MARKET_SUNDAY_OPEN_UTC must be HH:MM"
fi
if [[ -n "${MARKET_FRIDAY_CLOSE_UTC:-}" ]]; then
	friday_close=$(parse_hhmm "$MARKET_FRIDAY_CLOSE_UTC") || fail "config: MARKET_FRIDAY_CLOSE_UTC must be HH:MM"
fi

open_grace_min=$((bar_interval * 2))
if ((open_grace_min < 15)); then open_grace_min=15; fi
if ((open_grace_min > 60)); then open_grace_min=60; fi

holiday=0
holiday_label="$today"
if [[ -n "${MARKET_HOLIDAYS:-}" ]]; then
	IFS=',' read -r -a holiday_list <<<"$MARKET_HOLIDAYS"
	for entry in "${holiday_list[@]}"; do
		entry="${entry//[[:space:]]/}"
		if [[ "$entry" == "$today" || "$entry" == "${today}="* ]]; then
			holiday=1
		fi
	done
fi

core_market_closed="false"
core_market_reason=""
core_holiday_name=""
if settings_json=$(timeout "$TIMEOUT" "${DC[@]}" exec -T core curl -fsS --max-time 5 http://127.0.0.1:8080/api/settings 2>/dev/null); then
	core_market_closed=$(jq -r '.market_closed // false' <<<"$settings_json" 2>/dev/null || echo "false")
	core_market_reason=$(jq -r '.market_closed_reason // ""' <<<"$settings_json" 2>/dev/null || echo "")
	core_holiday_name=$(jq -r '.market_holiday_name // ""' <<<"$settings_json" 2>/dev/null || echo "")
fi
if [[ "$core_market_closed" == "true" && ("$core_market_reason" == "holiday" || "$core_market_reason" == "holiday_early_close") ]]; then
	holiday=1
	if [[ -n "$core_holiday_name" ]]; then
		holiday_label="${core_holiday_name} (${core_market_reason})"
	fi
fi

if [[ -n "${MARKET_MONDAY_OPEN_UTC:-}" ]]; then
	monday_open="$MARKET_MONDAY_OPEN_UTC"
	monday_open_min=$(parse_hhmm "$monday_open") || fail "config: MARKET_MONDAY_OPEN_UTC must be HH:MM"
elif [[ -n "$monday_open_hist" ]]; then
	monday_open_min="$monday_open_hist"
	printf -v monday_open '%02d:%02d' $((monday_open_min / 60)) $((monday_open_min % 60))
else
	monday_open="06:00"
	monday_open_min=360
fi

closed_note=""
if ((holiday == 1)); then
	closed_note="market closed (holiday ${holiday_label}, last bar ${age}s old)"
elif ((dow == 6)) && [[ "$saturday_open" == "false" ]]; then
	closed_note="market closed (weekend, last bar ${age}s old)"
elif ((dow == 7)); then
	if [[ -z "$sunday_open" ]]; then
		closed_note="market closed (weekend, last bar ${age}s old)"
	elif ((now_min < sunday_open)); then
		closed_note="market closed (before Sunday open, last bar ${age}s old)"
	elif ((now_min < sunday_open + open_grace_min)); then
		closed_note="market opening (Sunday opening grace, last bar ${age}s old)"
	fi
elif ((dow == 5)) && [[ -n "$friday_close" ]] && ((now_min > friday_close)); then
	closed_note="market closed (after Friday close, last bar ${age}s old)"
fi
if [[ -z "$closed_note" ]]; then
	if ((dow == 1)) && [[ "$saturday_open" == "false" && -z "$sunday_open" ]] &&
		((now_min < monday_open_min + open_grace_min)); then
		closed_note="market opening (Monday before ${monday_open} UTC, last bar ${age}s old)"
	elif ((in_session == 0)); then
		closed_note="market closed (outside session ${sess_start}-${sess_end} UTC, last bar ${age}s old)"
	fi
fi
if [[ -n "$closed_note" ]]; then
	bar_note="$closed_note"
else
	((age <= MAX_BAR_AGE)) || fail "bar_stale: last bar is ${age}s old (limit ${MAX_BAR_AGE}s)"
	bar_note="last bar ${age}s old"
fi
connections=$(jq -r '.db_connections // 0' <<<"$metrics")
[[ "$connections" =~ ^[0-9]+$ ]] || fail "core_metrics: invalid db_connections"
((connections <= 80)) || fail "db_connections: ${connections} exceeds 80"

halted=$(jq -r '.halted' <<<"$metrics")
if [[ "$halted" == "true" ]]; then
	echo "warning: account is halted" >&2
elif [[ "$halted" != "false" ]]; then
	fail "core_metrics: invalid halted flag"
fi
if [[ "$paused" == "true" ]]; then
	echo "warning: live workspace is paused" >&2
fi

echo "ok: ${service_count} services, metrics fresh, ${bar_note}"
