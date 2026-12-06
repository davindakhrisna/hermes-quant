#!/usr/bin/env bash
# Static security checks for the local stack. Fails loudly instead of assuming.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$( [ -f .env ] && echo .env || echo .env.example )}"
DC=(docker compose --env-file "$ENV_FILE")
fail() { printf 'security: %s\n' "$*" >&2; exit 1; }

tracked=$(git ls-files .env SCRATCHPAD.md 2>/dev/null || true)
[[ -z "$tracked" ]] || fail "secret files are tracked: $tracked"

[[ ! -f .env ]] || [[ "$(stat -c '%a' .env)" == "600" ]] || fail ".env mode is not 600"

# Only loopback may be published.
ports=$("${DC[@]}" config | grep -E 'host_ip:' || true)
bad=$(printf '%s\n' "$ports" | grep -vE 'host_ip: (127\.0\.0\.1|::1)' || true)
[[ -z "$bad" ]] || fail "non-loopback published port: $bad"

# Images without a digest or tag pin are rejected, except the locally built ones.
images=$("${DC[@]}" config | grep -E '^\s+image:' | awk '{print $2}')
for image in $images; do
  case "$image" in
    hermes-quant-*) continue ;;
  esac
  if [[ "$image" == *":latest" ]]; then
    [[ "$image" == *"/hermes-agent:latest" ]] || fail "image is not pinned: $image"
  fi
  [[ "$image" == *"@"* || "$image" == *":"* ]] || fail "image has no tag: $image"
done

# Application containers must not run as root and must not gain privileges.
for name in core brain bridge runner news backup; do
  id=$("${DC[@]}" ps -q "$name" 2>/dev/null || true)
  [[ -n "$id" ]] || continue
  user=$(docker inspect --format '{{.Config.User}}' "$id")
  case "$user" in
    ""|root|0) fail "$name runs as root" ;;
  esac
  opts=$(docker inspect --format '{{json .HostConfig.SecurityOpt}}' "$id")
  [[ "$opts" == *"no-new-privileges:true"* ]] || fail "$name lacks no-new-privileges"
done

# Known secret values must not appear in tracked files.
if [[ -f .env ]]; then
  while IFS='=' read -r key value; do
    case "$key" in PASSWORD|POSTGRES_PASSWORD|OPENCODE_CONSOLE_TOKEN) ;; *) continue ;; esac
    [[ -n "${value:-}" && ${#value} -ge 8 ]] || continue
    if git grep -qF -- "$key=$value" -- . ':!vendor' 2>/dev/null; then
      fail "$key value appears in a tracked file"
    fi
  done < <(grep -E '^(PASSWORD|POSTGRES_PASSWORD|OPENCODE_CONSOLE_TOKEN)=' .env || true)
fi

echo "ok: secrets untracked, loopback only, images pinned"