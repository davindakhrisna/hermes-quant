#!/usr/bin/env bash
# End-to-end check of the Quant dashboard plugin: discovery, enable state,
# bundle delivery and the proxied control-plane API.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "skip plugin check: no $ENV_FILE" >&2
	exit 0
}
user="$(sed -n 's/^CUSTOM_USER=//p' "$ENV_FILE" | head -1)"
pass="$(sed -n 's/^PASSWORD=//p' "$ENV_FILE" | head -1)"
[[ -n "$user" && -n "$pass" ]] || {
	echo "skip plugin check: dashboard credentials missing" >&2
	exit 0
}

base="http://127.0.0.1:9119"
jar="$(mktemp)"
trap 'rm -f "$jar"' EXIT

curl -s -o /dev/null --max-time 3 "$base/login" || {
	echo "skip plugin check: dashboard unreachable" >&2
	exit 0
}

login_body=$(jq -n --arg u "$user" --arg p "$pass" '{username:$u, password:$p, provider:"basic"}')
code=$(curl -s -c "$jar" -o /dev/null -w "%{http_code}" -X POST \
	-H "Content-Type: application/json" \
	-d "$login_body" \
	"$base/auth/password-login")
[[ "$code" == "200" ]] || {
	echo "FAIL plugin: dashboard login returned $code" >&2
	exit 1
}
echo "ok  plugin: dashboard session"

curl -s -b "$jar" "$base/api/dashboard/plugins" | jq -e '.[] | select(.name == "quant" and .tab.path == "/quant" and .has_api == true)' >/dev/null ||
	{
		echo "FAIL plugin: quant not registered by the dashboard" >&2
		exit 1
	}
echo "ok  plugin: registered with tab /quant and api"

curl -s -b "$jar" "$base/api/plugins/quant/state" | jq -e '.gate_target == 200 and (.equity | type == "number")' >/dev/null ||
	{
		echo "FAIL plugin: state proxy did not return control-plane data" >&2
		exit 1
	}
echo "ok  plugin: state proxy returns core data"

code=$(curl -s -b "$jar" -o /dev/null -w "%{http_code}" "$base/dashboard-plugins/quant/dist/index.js")
[[ "$code" == "200" ]] || {
	echo "FAIL plugin: bundle not served ($code)" >&2
	exit 1
}
echo "ok  plugin: bundle served"
