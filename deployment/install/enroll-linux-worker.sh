#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ "$(id -u)" != 0 && "$(uname -s)" == Linux ]] || { echo "Run as your normal Linux user." >&2; exit 2; }
[[ ( $# == 1 || $# == 2 ) && "$1" =~ ^[A-Za-z0-9._-]{1,80}$ ]] || { echo "Usage: $0 NODE_ID [CONTROLLER_API_URL]" >&2; exit 2; }
node="$1"
repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
base="$HOME/.local/share/personal-ai-worker"
cfg="$HOME/.config/personal-ai-worker"
api="${2:-${CONEALE_WORKER_API_URL:-}}"
# Never silently enroll against a legacy hard-coded controller address.
python3 - "$api" <<'PYURL'
import sys,ipaddress
from urllib.parse import urlsplit
p=urlsplit(sys.argv[1])
try:
    address=ipaddress.ip_address(p.hostname or "")
    private_tailnet=address in ipaddress.ip_network("100.64.0.0/10")
except ValueError:
    private_tailnet=False
assert p.hostname and not p.username and not p.password and not p.query and not p.fragment and not any(c.isspace() for c in sys.argv[1]), "Supply the verified controller API URL"
assert p.scheme=="https" or (p.scheme=="http" and private_tailnet), "Use HTTPS or a verified private Tailscale IPv4 endpoint"
PYURL
api="${api%/}"
transport=${CONEALE_NODE_TRANSPORT:-tailscale}
if [[ "$transport" == ssh_public ]]; then
 [[ "$node" == lightning-01 && "$api" == https://* ]] || { echo 'Public SSH enrollment is restricted to the reviewed Lightning node and HTTPS API.' >&2; exit 2; }
 ip=""
elif [[ "$transport" == tailscale ]]; then
 command -v tailscale >/dev/null
 ip="$(tailscale ip -4 | head -1)"
 [[ -n "$ip" ]] || { echo "Connect Tailscale first." >&2; exit 2; }
else
 echo 'Unsupported worker transport' >&2; exit 2
fi
command -v python3 >/dev/null
command -v systemctl >/dev/null
command -v git >/dev/null
# Do not accidentally replace a working enrollment.
[[ ! -e "$cfg/node-token" ]] || { echo "Existing worker credential preserved; use its current service." >&2; exit 2; }
mkdir -p "$base" "$cfg/pending-results" "$HOME/.config/systemd/user"
chmod 700 "$base" "$cfg" "$cfg/pending-results"
git -C "$repo" archive HEAD node-agent node_agent control-plane control_plane | tar -xf - -C "$base"
python3 -m venv "$base/.venv"
"$base/.venv/bin/python" -m pip install 'httpx>=0.27,<1'
read -rsp 'Node credential issued by the Oracle controller: ' token
echo
[[ "$token" =~ ^pai_node_[A-Za-z0-9_-]{40,100}$ ]] || { echo "Invalid credential format" >&2; exit 2; }
printf '%s\n' "$token" > "$cfg/node-token"
unset token
chmod 600 "$cfg/node-token"
# Verify authentication using heartbeat only, before enabling execution.
if ! "$base/.venv/bin/python" - "$api" "$node" "$ip" "$cfg/node-token" <<'PY'
import sys, platform, os
from pathlib import Path
import httpx
api,node,ip,path=sys.argv[1:]
r=httpx.post(f"{api}/v1/nodes/{node}/heartbeat",headers={"Authorization":"Bearer "+Path(path).read_text().strip()},json={"node_id":node,"hostname":platform.node(),"architecture":platform.machine(),"tailscale_ip":ip,"cpu_count":os.cpu_count(),"status":"healthy"},timeout=15,trust_env=False)
r.raise_for_status()
PY
then
  rm -f "$cfg/node-token"
  echo "Heartbeat failed; worker not started." >&2
  exit 1
fi
cat > "$HOME/.config/systemd/user/personal-ai-worker.service" <<EOF
[Unit]
Description=Coneale Personal AI Linux execution worker
[Service]
Type=simple
WorkingDirectory=%h/.local/share/personal-ai-worker
Environment=PAI_NODE_ID=$node
Environment=PAI_API_URL=$api
Environment=PAI_TAILSCALE_IP=$ip
Environment=PAI_NODE_TIER=worker
Environment=PAI_NODE_TOKEN_FILE=%h/.config/personal-ai-worker/node-token
Environment=PAI_NODE_PENDING_DIR=%h/.config/personal-ai-worker/pending-results
ExecStart=%h/.local/share/personal-ai-worker/.venv/bin/python -m node_agent.cli
Restart=on-failure
RestartSec=5
UMask=0077
[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now personal-ai-worker.service
systemctl --user is-active personal-ai-worker.service
echo "Worker enrolled. To keep it running after logout, optionally enable linger with loginctl enable-linger $(id -un)."
