#!/usr/bin/env bash
# Execute from the normal Pi user; GCP must permit the existing private SSH and sudo.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
auth="$repo/deployment/gcp/hermes_auth"
target=bchbenjamin@ai-gateway-hermes.tail7fd6e5.ts.net
# Only non-secret, reviewed source files cross the private tailnet.
tar -C "$auth" -cf - src/server.js src/interaction-ui.js src/pg-adapter.js src/grant-control.js src/policy.js update-live-ui.sh |
  tailscale ssh "$target" -F /dev/null -T -o BatchMode=yes -o ConnectTimeout=15   'set -eu; umask 077; d=$(mktemp -d); trap "rm -rf -- \"$d\"" EXIT; tar -xf - -C "$d"; sudo -n bash "$d/update-live-ui.sh" "$d/src"'
