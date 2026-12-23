#!/usr/bin/env bash
# End-to-end check of the Quant dashboard plugin: discovery, enable state,
# bundle delivery and the proxied control-plane API.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
[[ -f "$ENV_FILE" ]] || {
	echo "FAIL plugin: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
env_value() {
	sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 |
		sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
user="$(env_value CUSTOM_USER)"
pass="$(env_value PASSWORD)"
port="$(env_value HERMES_PORT)"
port="${port:-9119}"
[[ -n "$user" && -n "$pass" ]] || {
	echo "FAIL plugin: dashboard credentials missing in $ENV_FILE" >&2
	exit 1
}
case "${user,,}:${pass,,}" in
username:* | *:securepassword | *:change-me* | *:password)
	echo "FAIL plugin: dashboard credentials are still placeholders in $ENV_FILE" >&2
	exit 1
	;;
esac

base="http://127.0.0.1:$port"
jar="$(mktemp)"
trap 'rm -f "$jar"' EXIT

curl -fsS -o /dev/null --max-time 5 "$base/login" || {
	echo "FAIL plugin: dashboard unreachable at $base" >&2
	exit 1
}

login_body=$(jq -n --arg u "$user" --arg p "$pass" '{username:$u, password:$p, provider:"basic"}')
code=$(curl -sS --max-time 5 -c "$jar" -o /dev/null -w "%{http_code}" -X POST \
	-H "Content-Type: application/json" \
	-d "$login_body" \
	"$base/auth/password-login")
[[ "$code" == "200" ]] || {
	echo "FAIL plugin: dashboard login returned $code" >&2
	exit 1
}
echo "ok  plugin: dashboard session"

curl -fsS --max-time 5 -b "$jar" "$base/api/dashboard/plugins" | jq -e '.[] | select(.name == "quant" and .tab.path == "/quant" and .has_api == true)' >/dev/null ||
	{
		echo "FAIL plugin: quant not registered by the dashboard" >&2
		exit 1
	}
echo "ok  plugin: registered with tab /quant and api"

curl -fsS --max-time 5 -b "$jar" "$base/api/plugins/quant/state" | jq -e '.gate_target == 200 and (.equity | type == "number")' >/dev/null ||
	{
		echo "FAIL plugin: state proxy did not return control-plane data" >&2
		exit 1
	}
echo "ok  plugin: state proxy returns core data"

code=$(curl -sS --max-time 5 -b "$jar" -o /dev/null -w "%{http_code}" "$base/dashboard-plugins/quant/dist/index.js")
[[ "$code" == "200" ]] || {
	echo "FAIL plugin: bundle not served ($code)" >&2
	exit 1
}
echo "ok  plugin: bundle served"
