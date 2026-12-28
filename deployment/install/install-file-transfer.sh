#!/usr/bin/env bash
# Owner-local install only; no production services or roots changed.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ $(id -u) != 0 ]] || { echo 'Run as the workspace owner, not root' >&2; exit 1; }
install -d -m 0700 "$HOME/.local/bin"
if [[ -e "$HOME/.local/bin/coneale-transfer" ]]; then
  cp -p "$HOME/.local/bin/coneale-transfer" "$HOME/.local/bin/coneale-transfer.backup.$(date +%s)"
fi
install -m 0700 "$repo/integrations/files/transfers.py" "$HOME/.local/bin/coneale-transfer"
echo 'Installed binary transfer controller. Existing node-agent also needs this reviewed release.'
