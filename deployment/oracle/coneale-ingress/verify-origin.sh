#!/usr/bin/env bash
set -euo pipefail
base=${CONEALE_ORIGIN_BASE:-http://127.0.0.1:18087}
status() { curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$@"; }

for path in \
  '/.well-known/oauth-authorization-server/pi' \
  '/.well-known/oauth-protected-resource/pi/mcp/mcp' \
  '/pi/.well-known/openid-configuration'; do
  code=$(status "$base$path")
  [[ "$code" == 200 ]] || { echo "Expected 200 for $path, got $code" >&2; exit 1; }
done

headers=$(curl -sS -D - -o /dev/null --max-time 10 -X POST \
  -H 'Content-Type: application/json' --data '{}' "$base/pi/mcp/mcp")
code=$(printf '%s\n' "$headers" | awk 'toupper($1) ~ /^HTTP\// { value=$2 } END { print value }')
[[ "$code" == 401 ]] || { echo "Expected unauthenticated MCP 401, got $code" >&2; exit 1; }
printf '%s\n' "$headers" | grep -qi '^www-authenticate: Bearer .*resource_metadata="https://relay-gcp\.bchbenjamin\.in/\.well-known/oauth-protected-resource/pi/mcp/mcp"' || {
  echo 'MCP 401 challenge did not preserve the registered OAuth resource metadata URL.' >&2
  exit 1
}
code=$(status -X POST -H 'Content-Type: application/json' --data '{}' "$base/pi/token/introspection")
[[ "$code" == 404 ]] || { echo "Expected private introspection 404, got $code" >&2; exit 1; }
# The private app may reach only the exact Hermes API endpoints, with its
# exact frontend Origin and a bearer credential. The API validates the key.
for path in '/hermes-api/v1/chat/completions' '/hermes-api/api/sessions' '/hermes-api/api/sessions/test-session/messages'; do
  code=$(status -H 'Origin: https://attacker.example' "$base$path")
  [[ "$code" == 403 ]] || { echo "Expected wrong-origin 403 for $path, got $code" >&2; exit 1; }
  code=$(status -H 'Origin: https://ai.bchbenjamin.in' "$base$path")
  [[ "$code" == 401 ]] || { echo "Expected missing-bearer 401 for $path, got $code" >&2; exit 1; }
done
code=$(status -X POST -H 'Origin: https://ai.bchbenjamin.in' -H 'Authorization: Bearer dummy' -H 'Content-Type: application/json' --data '{}' "$base/hermes-api/v1/chat/completions")
[[ "$code" == 401 ]] || { echo "Expected Hermes API to reject an invalid bearer with 401, got $code" >&2; exit 1; }
code=$(status "$base/hermes-api/v1/responses")
[[ "$code" == 404 ]] || { echo "Expected unsupported Hermes route 404, got $code" >&2; exit 1; }
code=$(status "$base/anything-not-allowlisted")
[[ "$code" == 404 ]] || { echo "Expected unknown path 404, got $code" >&2; exit 1; }
if ss -H -lnt '( sport = :18087 )' | awk '{print $4}' | grep -Ev '^127\.0\.0\.1:18087$' | grep -q .; then
  echo 'Origin proxy is listening outside loopback.' >&2
  exit 1
fi
echo 'Origin checks passed: metadata=200, MCP challenge=401, app Hermes routes enforce exact Origin and the Hermes API rejects invalid bearer credentials, unsupported routes=404, loopback-only.'
