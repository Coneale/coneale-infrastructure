#!/usr/bin/env bash
# Owner-local bootstrap only. Never invoke through an external MCP worker.
# Reviewed release source and existing production dependencies are required.
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 ]] || { echo 'Run this installer in your own administrator session on Oracle.' >&2; exit 1; }
[[ $(hostname -s) == hermes-network-vnic ]] || { echo 'Wrong production host.' >&2; exit 1; }
[[ $(tailscale ip -4) == 100.124.153.66 ]] || { echo 'Unexpected Oracle tailnet address.' >&2; exit 1; }
stage=$(realpath -- "${1:?Supply the extracted reviewed release directory}")
[[ -d "$stage" && -f "$stage/RELEASE" ]] || { echo 'Missing release manifest.' >&2; exit 1; }
release=$(cat "$stage/RELEASE")
[[ "$release" =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid release identifier.' >&2; exit 1; }
approved_task_id=""
if [[ "${2:-}" == "--approved-task-id" ]]; then
 approved_task_id=${3:-}
 [[ $# == 3 && "$approved_task_id" =~ ^task_[a-f0-9]{24}$ ]] || { echo 'Invalid approved-task invocation.' >&2; exit 1; }
 [[ "$approved_task_id" == "${CONEALE_APPROVED_TASK_ID:-}" && "$release" == "${CONEALE_APPROVED_RELEASE:-}" ]] || { echo 'Task or release does not match executor authorization.' >&2; exit 1; }
 [[ "${CONEALE_APPROVED_ARCHIVE_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || { echo 'Approved source archive integrity metadata is missing.' >&2; exit 1; }
 archive=${CONEALE_APPROVED_ARCHIVE_PATH:-}
 # The initial executor passed source/release.tar, but stored it beside source.
 # Accept that legacy locator only within a private, root-owned executor stage.
 if [[ "$archive" == "$stage/release.tar" && ! -e "$archive" ]]; then
  [[ "$stage" =~ ^/var/lib/coneale-maintenance/staging/release-[A-Za-z0-9_]+/source$ ]] &&
   [[ $(stat -c '%u:%a' -- "$stage/..") == 0:700 ]] || { echo 'Untrusted legacy archive location.' >&2; exit 1; }
  archive="$stage/../release.tar"
 fi
 [[ -f "$archive" && ! -L "$archive" && $(stat -c '%u:%a' -- "$archive") == 0:600 ]] || { echo 'Approved source archive is missing or has unsafe permissions.' >&2; exit 1; }
 [[ -f "$stage/SOURCE_ARCHIVE_SHA256" && "$(cat "$stage/SOURCE_ARCHIVE_SHA256")" == "$CONEALE_APPROVED_ARCHIVE_SHA256" ]] || { echo 'Approved source archive manifest mismatch.' >&2; exit 1; }
 archive_actual=$(sha256sum -- "$archive" | cut -d' ' -f1)
 [[ "$archive_actual" == "$CONEALE_APPROVED_ARCHIVE_SHA256" ]] || { echo 'Approved source archive checksum mismatch.' >&2; exit 1; }
 python3 - "$stage/RELEASE" "$approved_task_id" "$release" <<'PY'
import json,pathlib,sqlite3,sys
env=pathlib.Path('/etc/personal-ai/api.env').read_text().splitlines()
values=[line.partition('=')[2].strip().strip('"\'') for line in env if line.startswith('PAI_DB_PATH=')]
if len(values)!=1 or not values[0].startswith('/'):
    raise SystemExit('Could not identify the production control-plane database')
db=sqlite3.connect('file:'+values[0]+'?mode=ro',uri=True,timeout=5)
db.row_factory=sqlite3.Row
row=db.execute('SELECT task_id,target_node,operation,payload_json,required_scope,client_id,status,approved,requires_approval,claimed_at FROM tasks WHERE task_id=?',(sys.argv[2],)).fetchone()
expected={'action':'deploy_hermes_control_plane','release':sys.argv[3]}
if not row or row['target_node']!='oracle' or row['operation']!='owner_maintenance' or json.loads(row['payload_json'])!=expected or row['required_scope']!='deploy:execute' or row['status']!='running' or row['approved']!=1 or row['requires_approval']!=1 or not row['claimed_at'] or row['client_id'].startswith('owner-approval-bridge-'):
    raise SystemExit('Exact Telegram-approved deployment authorization is not current')
PY
 echo "Installing exact Telegram-approved control-plane release $release."
else
 [[ -z "${2:-}" ]] || { echo 'Unexpected installer arguments.' >&2; exit 1; }
 [[ -t 0 ]] || { echo 'Interactive owner session required for manual bootstrap.' >&2; exit 1; }
 echo "Oracle owner-controls bootstrap: $release"
 echo 'Updates API, MCP and OAuth source only; preserves the existing databases, credentials and service units.'
 read -r -p 'Type the full reviewed release SHA to authorize installation: ' confirmation
 [[ "$confirmation" == "$release" ]] || { echo 'Not authorized.' >&2; exit 1; }
fi

api=/opt/personal-ai
auth=/opt/hermes-auth
authenv=/etc/hermes-auth/hermes-auth.env
apienv=/etc/personal-ai/api.env
mcpenv=/etc/personal-ai/mcp.env
maintenanceenv=/etc/personal-ai/maintenance-executor.env
approvalfile=/etc/hermes-auth/approval-api-token
consolefile=/etc/hermes-auth/console-api-token
botfile=/etc/hermes-auth/approval-telegram-token
node=/opt/node-v24.22.3-linux-x64/bin/node
[[ -x "$node" && -x "$api/.venv/bin/python" && -f "$authenv" && -f "$apienv" ]]
for unit in personal-ai-api personal-ai-mcp hermes-auth; do systemctl is-active --quiet "$unit"; done
# No production dependency installation or changes to package versions.
cmp -s "$stage/deployment/gcp/hermes_auth/package-lock.json" "$auth/package-lock.json" || {
  echo 'OAuth dependency lockfile differs. Stop and review the release dependency changes.' >&2; exit 1;
}
api_files=(
 deployment/oracle/native-mcp-admin.py
 control-plane/config.py
 control-plane/approval_policy.py
 control-plane/authorization/scopes.py
 control-plane/package_management.py
 control-plane/node_lifecycle.py
 control-plane/ssh_nodes.py
 control-plane/remote_ssh.py
 control-plane/worker_admin.py
 control-plane/execution_placement.py
 control-plane/owner_maintenance.py
 control-plane/chatgpt_import.py
 control-plane/storage.py
 control-plane/cloud/__init__.py
 control-plane/cloud/registry.py
 control-plane/cloud/lightning.py
 control-plane/cloud/lightning_provider.py
 control-plane/task-router/router.py
 personal-ai-api/server/app.py
 personal-ai-api/routes/cloud.py
 personal-ai-api/routes/browser.py
 personal-ai-api/routes/gateway.py
 personal-ai-api/routes/ssh_nodes.py
 personal-ai-api/routes/nodes.py
 personal-ai-api/routes/tasks.py
 personal-ai-api/routes/context.py
 personal-ai-api/routes/auth.py
 personal-ai-api/auth/oauth_introspection.py
 pai_mcp/server.py
 pai_mcp/integrations.py
 pai_mcp/adapter.py
 pai_mcp/instructions.py
 pai_mcp/capability_catalog.json
 integrations/files/transfers.py
 integrations/__init__.py
 integrations/beeper/__init__.py
 integrations/beeper/cli_executor.py
 pai_mcp/shared_skills/shared-context/SKILL.md
 pai_mcp/shared_skills/shared-context/UPSTREAM.json
 pai_mcp/shared_skills/worker-routing/SKILL.md
 pai_mcp/shared_skills/worker-routing/UPSTREAM.json
 pai_mcp/shared_skills/beeper-cli/SKILL.md
 pai_mcp/shared_skills/coneale-motion-design/SKILL.md
 pai_mcp/shared_skills/coneale-motion-design/UPSTREAM.json
 pai_mcp/shared_skills/coneale-motion-design/reference/repositories.md
 pai_mcp/shared_skills/beeper-cli/UPSTREAM.json
 pai_mcp/shared_skills/video-production/SKILL.md
 pai_mcp/shared_skills/video-production/UPSTREAM.json
 pai_mcp/shared_skills/video-production/reference/repositories.md
 pai_mcp/shared_skills/video-production/reference/repositories.json
 pai_mcp/shared_skills/study-notes/SKILL.md
 pai_mcp/shared_skills/study-notes/UPSTREAM.json
 pai_mcp/shared_skills/study-notes/reference/notes-prompt.md
 pai_mcp/shared_skills/study-notes/reference/workflow.md
 pai_mcp/shared_skills/claude-design/LICENSE
 pai_mcp/shared_skills/claude-design/SKILL.md
 pai_mcp/shared_skills/claude-design/UPSTREAM.json
 pai_mcp/shared_skills/claude-design/reference/upstream.md
 pai_mcp/shared_skills/coneale-branch-finish/SKILL.md
 pai_mcp/shared_skills/coneale-branch-finish/UPSTREAM.json
 pai_mcp/shared_skills/coneale-project-audit/SKILL.md
 pai_mcp/shared_skills/coneale-project-audit/UPSTREAM.json
 pai_mcp/shared_skills/dogfood/LICENSE
 pai_mcp/shared_skills/dogfood/SKILL.md
 pai_mcp/shared_skills/dogfood/UPSTREAM.json
 pai_mcp/shared_skills/dogfood/reference/upstream.md
 pai_mcp/shared_skills/humanizer/LICENSE
 pai_mcp/shared_skills/humanizer/SKILL.md
 pai_mcp/shared_skills/humanizer/UPSTREAM.json
 pai_mcp/shared_skills/humanizer/reference/upstream.md
 pai_mcp/shared_skills/popular-web-designs/LICENSE
 pai_mcp/shared_skills/popular-web-designs/SKILL.md
 pai_mcp/shared_skills/popular-web-designs/UPSTREAM.json
 pai_mcp/shared_skills/popular-web-designs/reference/upstream.md
 pai_mcp/shared_skills/systematic-debugging/LICENSE
 pai_mcp/shared_skills/systematic-debugging/SKILL.md
 pai_mcp/shared_skills/systematic-debugging/UPSTREAM.json
 pai_mcp/shared_skills/systematic-debugging/reference/upstream.md
)
executor_file=deployment/oracle/maintenance-executor.py
executor_unit=deployment/oracle/coneale-maintenance-executor.service
swap_file=deployment/oracle/manage-extension-swap.py
swap_unit=deployment/oracle/coneale-oracle-extension-swap@.service
native_profile_files=(.hermes-pi/config.yaml .hermes-pi/SOUL.md .hermes-pi/skills/worker-routing/SKILL.md .hermes-pi/skills/shared-context/SKILL.md .hermes-pi/skills/browser-workflow/SKILL.md .hermes-pi/skills/study-notes/SKILL.md .hermes-pi/skills/video-production/SKILL.md)
for f in deployment/oracle/install-native-worker-profile.py deployment/oracle/worker-only-native-config.py integrations/hermes/worker-routing.md; do
 [[ -f "$stage/$f" && ! -L "$stage/$f" ]] || { echo "Reviewed release is missing native continuation component: $f" >&2; exit 1; }
done
[[ -f "$stage/$executor_file" && ! -L "$stage/$executor_file" && -f "$stage/$executor_unit" && ! -L "$stage/$executor_unit" ]] || { echo 'Reviewed release must include the constrained maintenance executor and unit.' >&2; exit 1; }
for f in "$swap_file" "$swap_unit"; do
 [[ -f "$stage/$f" && ! -L "$stage/$f" ]] || { echo "Reviewed release is missing swap maintenance component: $f" >&2; exit 1; }
done
for f in deployment/oracle/sync-owner-soul.py deployment/oracle/coneale-owner-soul-sync.service deployment/oracle/coneale-owner-soul-sync.path deployment/systemd/personal-ai-mcp.service; do
 [[ -f "$stage/$f" && ! -L "$stage/$f" ]] || { echo "Reviewed release is missing required owner-profile component: $f" >&2; exit 1; }
done
auth_files=(ssh-node-ui.js managed-node-ui.js gateway-client.js gateway-settings.js approval-bridge.js same-bot-relay.js same-bot-startup.js interaction-ui.js policy.js mcp-oauth.js mcp-upstream.js mcp-registry.js native-mcp-admin.js grant-control.js pg-adapter.js server.js)
for f in "${api_files[@]}"; do [[ -f "$stage/$f" && ! -L "$stage/$f" ]]; done
for f in "${auth_files[@]}"; do
 [[ -f "$stage/deployment/gcp/hermes_auth/src/$f" && ! -L "$stage/deployment/gcp/hermes_auth/src/$f" ]]
 "$node" --check "$stage/deployment/gcp/hermes_auth/src/$f"
done
# Read only the database location; never source or display the environment file.
db=$(python3 - "$apienv" <<'PY'
import pathlib,shlex,sys
values=[]
for line in pathlib.Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("PAI_DB_PATH="):
        values.extend(shlex.split(line.split("=",1)[1]))
if len(values)!=1 or not values[0].startswith("/") or not pathlib.Path(values[0]).is_file():
    raise SystemExit("Expected existing absolute PAI_DB_PATH in API environment")
print(values[0])
PY
)
# Existing bot token file is reused, otherwise owner enters it privately.
if [[ -f "$botfile" ]]; then
 [[ ! -L "$botfile" && $(stat -c %u "$botfile") == 0 ]] || exit 1
else
 # Reuse the already-authenticated Hermes bot configuration without printing
 # or copying its token through terminal output. Only root reads this 0600 file.
 bot_token=$(python3 - /home/opc/.hermes-pi/.env <<'PY'
import pathlib,re,shlex,stat,sys
p=pathlib.Path(sys.argv[1])
try:
    st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=1000 or stat.S_IMODE(st.st_mode)&0o077:
        raise ValueError()
    found=[]
    for line in p.read_text().splitlines():
        key,sep,value=line.partition('=')
        if sep and key.strip()=='TELEGRAM_BOT_TOKEN':
            value=value.strip()
            if value.startswith(('"',"'")):
                parsed=shlex.split(value,comments=False,posix=True)
                if len(parsed)!=1: raise ValueError()
                value=parsed[0]
            found.append(value)
    if len(found)!=1 or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',found[0]):
        raise ValueError()
    print(found[0])
except Exception:
    raise SystemExit(1)
PY
  ) || bot_token=''
 if [[ ! "$bot_token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ && -n "$approved_task_id" ]]; then
  echo 'Existing protected Telegram bot credential is required for an approved deployment.' >&2; exit 1
 fi
 if [[ ! "$bot_token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
  read -r -s -p 'Existing Hermes Telegram bot token (hidden): ' bot_token
  printf '\n'
 fi
 [[ "$bot_token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || { echo 'Invalid token format.' >&2; exit 1; }
fi
chat=$(python3 - "$authenv" <<'PY'
import pathlib,sys
values=[line.partition('=')[2].strip().strip('"\'') for line in pathlib.Path(sys.argv[1]).read_text().splitlines() if line.startswith('PAI_APPROVAL_TELEGRAM_OWNER_CHAT=')]
if len(values)==1: print(values[0])
PY
)
if [[ ! "$chat" =~ ^[1-9][0-9]{0,19}$ ]]; then
 [[ -z "$approved_task_id" ]] || { echo 'Existing verified private Telegram chat configuration is required.' >&2; exit 1; }
 read -r -p 'Your verified private Telegram chat ID (positive numeric ID): ' chat
fi
[[ "$chat" =~ ^[1-9][0-9]{0,19}$ ]] || { echo 'A private owner chat ID is required.' >&2; exit 1; }
executor_was_active=0; executor_was_enabled=0
fw_permanent_added=0; fw_runtime_added=0; fw_zone=""; fw_rule='rule family="ipv4" source address="100.86.220.83/32" port port="18083" protocol="tcp" accept'
systemctl is-active --quiet coneale-maintenance-executor.service && executor_was_active=1 || true
systemctl is-enabled --quiet coneale-maintenance-executor.service && executor_was_enabled=1 || true
backup=$(mktemp -d /var/backups/hermes-owner-controls.XXXXXX)
chmod 700 "$backup"
lightning_socket_was_enabled=0; lightning_socket_was_active=0
systemctl is-enabled --quiet coneale-lightning-provider.socket && lightning_socket_was_enabled=1 || true
systemctl is-active --quiet coneale-lightning-provider.socket && lightning_socket_was_active=1 || true
paths=(/usr/local/libexec/coneale-lightning-provider.py /etc/systemd/system/coneale-lightning-provider.socket /etc/systemd/system/coneale-lightning-provider.service /etc/personal-ai/lightning.json "$authenv" "$apienv" "$approvalfile" "$consolefile" "$botfile" /usr/local/libexec/coneale-maintenance-executor.py /etc/systemd/system/coneale-maintenance-executor.service)
paths+=(/usr/local/libexec/coneale-manage-extension-swap.py /etc/systemd/system/coneale-oracle-extension-swap@.service)
paths+=("$maintenanceenv" "$mcpenv" /etc/hermes-auth/mcp-registry-key /etc/hermes-auth/mcp-registry-broker-token /etc/personal-ai/mcp-registry-broker-token)
paths+=(/etc/personal-ai/remote-ssh-temporary-access.json)
paths+=(/var/lib/hermes-auth/coneale-mcp-registry.enc)
paths+=(/usr/local/libexec/coneale-sync-owner-soul.py /etc/systemd/system/coneale-owner-soul-sync.service /etc/systemd/system/coneale-owner-soul-sync.path /etc/systemd/system/personal-ai-mcp.service /var/lib/pai-mcp/owner/SOUL.md)
if [[ -z "$approved_task_id" ]]; then
  for f in "${native_profile_files[@]}"; do paths+=("/home/opc/$f"); done
fi
owner_soul_path_was_enabled=0
systemctl is-enabled --quiet coneale-owner-soul-sync.path && owner_soul_path_was_enabled=1 || true
native_gateway_was_active=0
native_profile_attempted=0
native_user_systemctl() { runuser -u opc -- env HOME=/home/opc XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus systemctl --user "$@"; }
native_user_systemctl is-active --quiet hermes-gateway-oracle.service && native_gateway_was_active=1 || true
relay_state=/var/lib/hermes-auth/same-bot-approvals.json
if [[ -f "$relay_state" && ! -L "$relay_state" ]]; then cp -a --parents "$relay_state" "$backup"; fi
for f in "${api_files[@]}"; do paths+=("$api/$f"); done
for f in "${auth_files[@]}"; do paths+=("$auth/src/$f"); done
for p in "${paths[@]}"; do
 if [[ -e "$p" ]]; then
  [[ -f "$p" && ! -L "$p" ]] || { echo "Unexpected destination type: $p" >&2; exit 1; }
  cp -a --parents "$p" "$backup"
 fi
done
printf '%s\n' "$release" > "$backup/RELEASE"
client="owner-approval-bridge-$(date -u +%Y%m%dT%H%M%S)-$$"
issued=0
phase=configuration
# Probes consume the entire response into a protected file. In particular,
# curl | grep -q can close its pipe early and make pipefail reject a valid page.
probe_dir="$backup/probes"
mkdir -m 700 "$probe_dir"
probe_services() {
 local unit
 for unit in personal-ai-api personal-ai-mcp hermes-auth; do
  if ! systemctl is-active --quiet "$unit.service"; then echo "Service $unit is not active" >&2; return 1; fi
 done
}
probe_mcp() {
 local status
 status=$(curl -q --noproxy '*' -sS --max-time 4 -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/mcp) || { echo 'MCP connection failed' >&2; return 1; }
 [[ "$status" == 401 ]] || { echo "MCP unauthorized probe: HTTP $status (expected 401)" >&2; return 1; }
}
probe_auth_health() {
 local expected="${1:-}" status
 status=$(curl -q --noproxy '*' -sS --max-time 4 -o "$probe_dir/health.json" -w '%{http_code}' http://100.124.153.66:18083/health) || { echo 'Private OAuth health connection failed' >&2; return 1; }
 [[ "$status" == 200 ]] || { echo "Private OAuth health: HTTP $status" >&2; return 1; }
 python3 - "$probe_dir/health.json" "$expected" <<'PY'
import json,sys
try:
    with open(sys.argv[1]) as f: data=json.load(f)
    assert data.get("status")=="ok"
    assert not sys.argv[2] or data.get("revision")==sys.argv[2]
except Exception:
    raise SystemExit("OAuth health response has wrong status or revision")
PY
}
wait_api() {
 for _ in $(seq 1 30); do
  if curl -q --noproxy '*' -fsS --max-time 2 http://127.0.0.1:8000/health >/dev/null 2>&1 && systemctl is-active --quiet personal-ai-api; then return 0; fi
  sleep 1
 done
 echo 'API health check failed' >&2
 return 1
}
run_db_cli() {
 local pai_uid pai_gid f stopped=0 rc=0
 pai_uid=$(id -u pai-api)
 pai_gid=$(id -g pai-api)
 if setpriv --reuid="$pai_uid" --regid="$pai_gid" --clear-groups true 2>/dev/null; then
  setpriv --reuid="$pai_uid" --regid="$pai_gid" --clear-groups env PAI_DB_PATH="$db" PYTHONPATH="$api" "$api/.venv/bin/python" -m personal_ai_api.cli "$@"
  return $?
 fi
 # Hardened executor units may drop CAP_SETUID; briefly quiesce API access so
 # root-executed SQLite writes never race or leave root-owned WAL/SHM files.
 if systemctl is-active --quiet personal-ai-api.service; then
  systemctl stop personal-ai-api.service >/dev/null
  stopped=1
 fi
 env PAI_DB_PATH="$db" PYTHONPATH="$api" "$api/.venv/bin/python" -m personal_ai_api.cli "$@" || rc=$?
 for f in "$db" "$db-wal" "$db-shm" "$db-journal"; do
  if [[ -e "$f" && ! -L "$f" ]]; then
   chown "$pai_uid:$pai_gid" "$f"
   chmod 0600 "$f"
  fi
 done
 if [[ "$stopped" == 1 ]]; then
  systemctl start personal-ai-api.service >/dev/null
  wait_api >/dev/null
 fi
 return "$rc"
}
rollback() {
  local failure_status=${1:-1}
  local failure_line=${2:-unknown}
  trap - ERR INT TERM
  set +e
  if [[ "$fw_permanent_added" == 1 && -n "$fw_zone" ]]; then firewall-cmd --permanent --zone="$fw_zone" --remove-rich-rule="$fw_rule" >/dev/null 2>&1 || true; fi
  if [[ "$fw_runtime_added" == 1 && -n "$fw_zone" ]]; then firewall-cmd --zone="$fw_zone" --remove-rich-rule="$fw_rule" >/dev/null 2>&1 || true; fi
  # Emit only a fixed-format diagnostic. Never print BASH_COMMAND, captured
  # output, environment values, or request payloads from this root installer.
  printf 'CONEALE_DEPLOYMENT_FAILURE phase=%s line=%s status=%s\n' \
    "${phase//[^a-zA-Z0-9_-]/_}" "${failure_line//[^0-9]/}" "${failure_status//[^0-9]/}" >&2
  echo "Installation failed; restoring files from $backup" >&2
  for p in "${paths[@]}"; do
   if [[ -f "$backup$p" ]]; then cp -a "$backup$p" "$p"; else rm -f -- "$p"; fi
  done
  if [[ "$issued" == 1 ]]; then
   run_db_cli revoke-client --client-id "$client" >/dev/null || true
  fi
  if [[ "$lightning_socket_was_enabled" == 0 ]]; then systemctl disable --now coneale-lightning-provider.socket >/dev/null 2>&1 || true; fi
  systemctl daemon-reload || true
  if [[ "$lightning_socket_was_active" == 1 ]]; then systemctl restart coneale-lightning-provider.socket || true; fi
  local restore_ok=1
  if [[ -z "$approved_task_id" ]]; then
   systemctl disable --now coneale-maintenance-executor.service >/dev/null 2>&1 || true
  fi
  for unit in personal-ai-api personal-ai-mcp hermes-auth; do
    systemctl reset-failed "$unit.service" || restore_ok=0
  done
  systemctl restart personal-ai-api.service || restore_ok=0
  wait_api || restore_ok=0
  systemctl reset-failed personal-ai-mcp.service || restore_ok=0
  systemctl restart personal-ai-mcp.service || restore_ok=0
  systemctl reset-failed hermes-auth.service || restore_ok=0
  systemctl restart hermes-auth.service || restore_ok=0
  if [[ "$owner_soul_path_was_enabled" == 1 ]]; then systemctl enable --now coneale-owner-soul-sync.path || restore_ok=0; else systemctl disable --now coneale-owner-soul-sync.path >/dev/null 2>&1 || true; fi
  if [[ "$native_profile_attempted" == 1 && "$native_gateway_was_active" == 1 ]]; then native_user_systemctl restart hermes-gateway-oracle.service || restore_ok=0; fi
  if [[ "$executor_was_enabled" == 1 ]]; then systemctl enable coneale-maintenance-executor.service || restore_ok=0; fi
  if [[ "$executor_was_active" == 1 && -z "$approved_task_id" ]]; then systemctl restart coneale-maintenance-executor.service || restore_ok=0; fi
  local ready=0
  for _ in $(seq 1 30); do
    if probe_services && probe_mcp && probe_auth_health; then ready=1; break; fi
    sleep 2
  done
  if [[ "$restore_ok" == 1 && "$ready" == 1 ]]; then
    echo "Rollback restored previous files and verified API/MCP/OAuth health. Recovery files: $backup" >&2
  else
    echo "Rollback health NOT verified. Recovery files: $backup" >&2
    systemctl show personal-ai-api personal-ai-mcp hermes-auth -p Id -p ActiveState -p Result >&2
  fi
  exit 1
}
trap 'rollback "$?" "$LINENO"' ERR INT TERM

# Install the permanent owner grant only for the dedicated AWARESPAN SSH
# target. The helper preserves unrelated policies and writes atomically.
phase=awarespan-ssh-policy
python3 "$stage/deployment/oracle/awarespan_ssh_policy.py" --install /etc/personal-ai/remote-ssh-temporary-access.json

# tailscale0 has no explicit firewalld zone on current Oracle Linux hosts, so
# packets fall through the default public zone. Permit only the GCP Tailscale
# peer to reach the issuer upstream; introspection remains private.
firewall-cmd --state >/dev/null
fw_zone=$(firewall-cmd --get-zone-of-interface=tailscale0 2>/dev/null || true)
if [[ ! "$fw_zone" =~ ^[A-Za-z0-9_-]+$ ]]; then fw_zone=$(firewall-cmd --get-default-zone); fi
[[ "$fw_zone" =~ ^[A-Za-z0-9_-]+$ ]] || { echo 'Could not determine the active firewalld zone for Tailscale.' >&2; false; }
firewall-cmd --list-all-zones > "$backup/firewall-before.txt"
chmod 0600 "$backup/firewall-before.txt"
if [[ -f "/etc/firewalld/zones/$fw_zone.xml" ]]; then cp -a "/etc/firewalld/zones/$fw_zone.xml" "$backup/firewalld-zone-before.xml"; fi
if ! firewall-cmd --permanent --zone="$fw_zone" --query-rich-rule="$fw_rule" >/dev/null; then
 firewall-cmd --permanent --zone="$fw_zone" --add-rich-rule="$fw_rule" >/dev/null
 fw_permanent_added=1
fi
if ! firewall-cmd --zone="$fw_zone" --query-rich-rule="$fw_rule" >/dev/null; then
 firewall-cmd --zone="$fw_zone" --add-rich-rule="$fw_rule" >/dev/null
 fw_runtime_added=1
fi
echo "Firewalld permits TCP/18083 only from GCP Tailscale peer 100.86.220.83 in zone $fw_zone."
[[ "$db" =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo 'Database path contains unsupported characters for the isolated executor environment.' >&2; false; }
printf 'PAI_DB_PATH=%s\n' "$db" > "$backup/maintenance-executor.env.new"
install -o root -g root -m 0600 "$backup/maintenance-executor.env.new" "$maintenanceenv"
rm -f "$backup/maintenance-executor.env.new"
if [[ ! -f "$botfile" ]]; then
 printf '%s\n' "$bot_token" > "$backup/new-bot-token"
 unset bot_token
 install -o root -g hermes-auth -m 0640 "$backup/new-bot-token" "$botfile"
 rm -f "$backup/new-bot-token"
fi
# Verify the existing bot can address exactly the selected private chat.
# No token or remote response body is printed.
python3 - "$botfile" "$chat" <<'PY'
import json,pathlib,sys,urllib.parse,urllib.request
token=pathlib.Path(sys.argv[1]).read_text().strip()
chat=sys.argv[2]
try:
    url="https://api.telegram.org/bot"+token+"/getChat"
    with urllib.request.urlopen(url, data=urllib.parse.urlencode({"chat_id":chat}).encode(), timeout=12) as r:
        response=json.load(r)
    if not response.get("ok") or response["result"]["type"]!="private" or str(response["result"]["id"])!=chat:
        raise ValueError()
except Exception:
    raise SystemExit("Could not verify that private Telegram chat. Open the existing bot and verify the ID.")
print("Owner private Telegram chat verified.")
PY
# Preserve the active approval credential when it already has the exact
# private service identity and one required scope. Rotating it on every
# upgrade would invalidate persisted Telegram callback state and could
# duplicate a still-pending notification.
reuse_approval=0
if [[ -e "$approvalfile" ]]; then
 [[ -f "$approvalfile" && ! -L "$approvalfile" && $(stat -c '%u:%g:%a' "$approvalfile") == "0:$(getent group hermes-auth | cut -d: -f3):640" ]] || { echo 'Existing approval credential file has unsafe ownership or permissions; stop for owner review.' >&2; false; }
 if python3 - "$approvalfile" <<'PY'
import json,pathlib,sys,urllib.request
try:
    token=pathlib.Path(sys.argv[1]).read_text().strip()
    req=urllib.request.Request("http://127.0.0.1:8000/v1/auth/me",headers={"Authorization":"Bearer "+token})
    with urllib.request.urlopen(req,timeout=6) as r: data=json.load(r)
    if not str(data.get("client_id","")).startswith("owner-approval-bridge-") or data.get("client_type")=="external-brain" or set(data.get("scopes",[]))!={"tasks:approve"}:
        raise ValueError()
except Exception:
    raise SystemExit(1)
PY
 then reuse_approval=1; fi
fi
if [[ "$reuse_approval" == 0 ]]; then
 # Dedicated non-external identity, scoped only to owner task decisions.
 # Never send this credential to a chatbot or put it in environment output.
 issued=1
 run_db_cli issue-token \
  --client-id "$client" --client-type admin --user owner --scopes tasks:approve > "$backup/new-api-token" || {
   echo 'Failed to issue approval bridge API token.' >&2
   false
  }
 [[ -s "$backup/new-api-token" ]]
 install -o root -g hermes-auth -m 0640 "$backup/new-api-token" "$approvalfile"
 rm -f "$backup/new-api-token"
fi
reuse_console=0
if [[ -e "$consolefile" ]]; then
 [[ -f "$consolefile" && ! -L "$consolefile" && $(stat -c '%u:%g:%a' "$consolefile") == "0:$(getent group hermes-auth | cut -d: -f3):640" ]] || { echo 'Existing console credential file has unsafe ownership or permissions; stop for owner review.' >&2; false; }
 if python3 - "$consolefile" <<'PY'
import json,pathlib,sys,urllib.request
try:
    token=pathlib.Path(sys.argv[1]).read_text().strip()
    req=urllib.request.Request("http://127.0.0.1:8000/v1/auth/me",headers={"Authorization":"Bearer "+token})
    with urllib.request.urlopen(req,timeout=6) as r: data=json.load(r)
    if not str(data.get("client_id","")).startswith("owner-console-") or data.get("client_type")=="external-brain" or not {"nodes:read","nodes:admin","tasks:approve","deploy:execute"} <= set(data.get("scopes",[])):
        raise ValueError()
except Exception:
    raise SystemExit(1)
PY
 then reuse_console=1; fi
fi
if [[ "$reuse_console" == 0 ]]; then
 console_client="owner-console-$(date -u +%Y%m%dT%H%M%S)-$$"
 run_db_cli issue-token \
  --client-id "$console_client" --client-type admin --user owner --scopes nodes:read,nodes:admin,tasks:approve,deploy:execute > "$backup/new-console-token" || {
   echo 'Failed to issue owner console API token.' >&2
   false
  }
 [[ -s "$backup/new-console-token" ]]
 install -o root -g hermes-auth -m 0640 "$backup/new-console-token" "$consolefile"
 rm -f "$backup/new-console-token"
fi
# Independent custom MCP registry credentials; never reuse OAuth or approval tokens.
# The existing private registry must remain decryptable across releases.
python3 - <<'PYREGISTRY'
import os,pathlib,secrets,stat,grp,re
auth=pathlib.Path('/etc/hermes-auth')
api=pathlib.Path('/etc/personal-ai')
key=auth/'mcp-registry-key'
tokens=(auth/'mcp-registry-broker-token',api/'mcp-registry-broker-token')
paths=(key,*tokens)
groups=(grp.getgrnam('hermes-auth').gr_gid,grp.getgrnam('hermes-auth').gr_gid,grp.getgrnam('pai-mcp').gr_gid)
def read(p,g):
    st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_gid!=g or stat.S_IMODE(st.st_mode)!=0o640:raise SystemExit('Unexpected custom registry credential permissions')
    data=p.read_text().strip()
    if not re.fullmatch(r'[a-f0-9]{64}',data):raise SystemExit('Invalid custom registry credential')
    return data
exists=[p.exists() or p.is_symlink() for p in paths]
if any(exists):
    if not all(exists):raise SystemExit('Incomplete custom registry credentials; recover existing files before continuing')
    values=[read(p,g) for p,g in zip(paths,groups)]
    if values[1]!=values[2] or values[0]==values[1]:raise SystemExit('Registry credential mismatch')
else:
    if pathlib.Path('/var/lib/hermes-auth/coneale-mcp-registry.enc').exists():raise SystemExit('Registry encryption key missing; preserve existing data')
    token=secrets.token_hex(32)
    for p,g,data in zip(paths,groups,(secrets.token_hex(32),token,token)):
        fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
        with os.fdopen(fd,'w') as f:
            os.fchown(f.fileno(),0,g);os.fchmod(f.fileno(),0o640)
            f.write(data+'\n');f.flush();os.fsync(f.fileno())
print('Independent registry credentials verified.')
PYREGISTRY
for f in "${api_files[@]}"; do
 install -d -o root -g root -m 0755 "$(dirname "$api/$f")"
 install -o root -g root -m 0644 "$stage/$f" "$api/$f"
done
# A socket-activated bridge uses the existing opc SSH/CLI identity. No key copy.
phase=lightning-provider-interface
install -o root -g root -m 0644 "$stage/deployment/oracle/lightning-provider.py" /usr/local/libexec/coneale-lightning-provider.py
for unit in coneale-lightning-provider.socket coneale-lightning-provider.service; do
 install -o root -g root -m 0644 "$stage/deployment/oracle/$unit" "/etc/systemd/system/$unit"
done
if [[ ! -e /etc/personal-ai/lightning.json ]]; then
 install -o root -g pai-api -m 0640 "$stage/deployment/oracle/lightning/policy.json" /etc/personal-ai/lightning.json
fi
systemctl daemon-reload
systemctl enable --now coneale-lightning-provider.socket
systemctl is-active --quiet coneale-lightning-provider.socket
# Policy remains disabled; installation never starts or upgrades a Studio.
# A Pi-local Beeper grant must never be mistaken for an Oracle Beeper grant.
# Remove it only when its exact cached bearer is still in the protected MCP
# environment; unrelated or separately issued credentials remain untouched.
python3 - "$mcpenv" /home/opc/.hermes-pi/mcp-tokens/beeper.json "$stage" <<'PY_BEEPER_PROVENANCE'
import json,os,pathlib,sys,tempfile
sys.path.insert(0,sys.argv[3])
from deployment.clients.beeper_credential import remove_mismatched_oracle_cache
env=pathlib.Path(sys.argv[1]);cache=pathlib.Path(sys.argv[2])
if not env.is_file() or env.is_symlink() or not cache.is_file() or cache.is_symlink():
    raise SystemExit('Expected protected MCP environment and Hermes Beeper credential cache')
before=env.read_text();data=json.loads(cache.read_text())
after,removed=remove_mismatched_oracle_cache(before,data)
if removed:
    st=env.stat();fd,tmp=tempfile.mkstemp(prefix='.mcp-env-',dir=env.parent)
    try:
        os.fchown(fd,st.st_uid,st.st_gid);os.fchmod(fd,st.st_mode&0o777)
        with os.fdopen(fd,'w') as output:
            output.write(after);output.flush();os.fsync(output.fileno())
        os.replace(tmp,env)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print('Removed only the exact mismatched-issuer Beeper bearer from Oracle MCP configuration.')
else:
    print('No matching wrong-issuer Beeper bearer was present in Oracle MCP configuration.')
PY_BEEPER_PROVENANCE
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0750 "$stage/deployment/oracle/sync-owner-soul.py" /usr/local/libexec/coneale-sync-owner-soul.py
install -d -o root -g root -m 0755 /etc/systemd/system
install -o root -g root -m 0644 "$stage/deployment/oracle/coneale-owner-soul-sync.service" /etc/systemd/system/coneale-owner-soul-sync.service
install -o root -g root -m 0644 "$stage/deployment/oracle/coneale-owner-soul-sync.path" /etc/systemd/system/coneale-owner-soul-sync.path
install -o root -g root -m 0644 "$stage/deployment/systemd/personal-ai-mcp.service" /etc/systemd/system/personal-ai-mcp.service
install -d -o root -g pai-mcp -m 0750 /var/lib/pai-mcp/owner
install -d -o root -g pai-api -m 0750 /etc/personal-ai/cloud
systemctl daemon-reload
systemctl start coneale-owner-soul-sync.service
systemctl enable --now coneale-owner-soul-sync.path >/dev/null
[[ -f /var/lib/pai-mcp/owner/SOUL.md && ! -L /var/lib/pai-mcp/owner/SOUL.md && $(stat -c '%u:%g:%a' /var/lib/pai-mcp/owner/SOUL.md) == "0:$(getent group pai-mcp | cut -d: -f3):640" ]]
install -o root -g root -m 0750 "$stage/$executor_file" /usr/local/libexec/coneale-maintenance-executor.py
install -o root -g root -m 0644 "$stage/$executor_unit" /etc/systemd/system/coneale-maintenance-executor.service
install -o root -g root -m 0750 "$stage/$swap_file" /usr/local/libexec/coneale-manage-extension-swap.py
install -o root -g root -m 0644 "$stage/$swap_unit" /etc/systemd/system/coneale-oracle-extension-swap@.service
systemctl daemon-reload
systemctl enable coneale-maintenance-executor.service >/dev/null
for f in "${auth_files[@]}"; do
 install -o root -g hermes-auth -m 0644 "$stage/deployment/gcp/hermes_auth/src/$f" "$auth/src/$f"
done
# Keep unrelated environment settings and permissions; atomically replace just
# the relevant approval configuration keys.
python3 - "$authenv" "$apienv" "$chat" <<'PY'
import os,pathlib,sys,tempfile
def update(name,values):
    p=pathlib.Path(name)
    st=p.stat()
    lines=[line for line in p.read_text().splitlines() if line.split("=",1)[0] not in values]
    lines.extend(k+"="+v for k,v in values.items())
    fd,tmp=tempfile.mkstemp(prefix=".owner-controls-",dir=p.parent)
    try:
        os.fchmod(fd,st.st_mode & 0o777)
        os.fchown(fd,st.st_uid,st.st_gid)
        with os.fdopen(fd,"w") as f:
            f.write("\n".join(lines)+"\n")
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
update(sys.argv[1],{
 "PAI_APPROVAL_TOKEN_FILE":"/etc/hermes-auth/approval-api-token",
 "PAI_CONSOLE_TOKEN_FILE":"/etc/hermes-auth/console-api-token",
 "PAI_APPROVAL_TELEGRAM_BOT_TOKEN_FILE":"/etc/hermes-auth/approval-telegram-token",
 "PAI_APPROVAL_TELEGRAM_OWNER_CHAT":sys.argv[3],
 "PAI_APPROVAL_STATE_FILE":"",
 "PAI_ROUTINE_APPROVAL_BOT_TOKEN_FILE":"",
 "PAI_SAME_BOT_APPROVALS":"1",
})
PY
# Sequential production restarts; no build or test workload on Oracle.
phase=api-restart
systemctl reset-failed personal-ai-api.service personal-ai-mcp.service hermes-auth.service
systemctl restart personal-ai-api.service
wait_api
phase=approval-identity
python3 - "$approvalfile" <<'PY'
import json,pathlib,sys,urllib.request
token=pathlib.Path(sys.argv[1]).read_text().strip()
req=urllib.request.Request("http://127.0.0.1:8000/v1/auth/me",headers={"Authorization":"Bearer "+token})
with urllib.request.urlopen(req,timeout=8) as r: identity=json.load(r)
if set(identity.get("scopes",[]))!={"tasks:approve"} or identity.get("client_type")=="external-brain":
    raise SystemExit("Unexpected approval-service permissions.")
print("Approval service identity verified.")
PY
phase=mcp-restart
systemctl reset-failed personal-ai-mcp.service
systemctl restart personal-ai-mcp.service
phase=oauth-restart
systemctl reset-failed hermes-auth.service
systemctl restart hermes-auth.service
phase=readiness
healthy=0
for _ in $(seq 1 30); do
 if probe_services && probe_mcp && probe_auth_health owner-controls-v8; then
  healthy=1; break
 fi
 sleep 2
done
if [[ "$healthy" != 1 ]]; then
  echo "Final readiness check failed; individual probe results:" >&2
  probe_services || true
  probe_mcp || true
  probe_auth_health owner-controls-v8 || true
  false
fi
# Verify registry readiness without exposing a secret to argv or logs.
python3 - "$probe_dir/health.json" <<'PYREGHEALTH'
import json,sys
with open(sys.argv[1]) as f:
    assert json.load(f).get("mcp_registry_ready") is True
PYREGHEALTH
if ! systemctl is-active --quiet coneale-maintenance-executor.service; then
 systemctl start coneale-maintenance-executor.service
fi
executor_ready=0
for _ in $(seq 1 20); do
 executor_state=$(systemctl show -p ActiveState --value coneale-maintenance-executor.service)
 executor_substate=$(systemctl show -p SubState --value coneale-maintenance-executor.service)
 if [[ "$executor_state" == active && "$executor_substate" == running ]]; then executor_ready=1; break; fi
 if [[ "$executor_state" == failed ]]; then break; fi
 sleep 1
done
[[ "$executor_ready" == 1 ]] || { echo 'Maintenance executor did not reach stable active/running state.' >&2; systemctl status coneale-maintenance-executor.service --no-pager >&2 || true; false; }
systemctl is-enabled --quiet coneale-maintenance-executor.service || { echo 'Maintenance executor is not enabled.' >&2; false; }
echo "Installed owner controls release $release. Backup: $backup"
echo "API, MCP unauthorized rejection, OAuth revision and maintenance executor verified."
# The existing polling client is adapted in place; no second bot poller is installed.
if [[ -z "$approved_task_id" ]]; then
 bash "$stage/deployment/oracle/install-same-bot-transport.sh" "$stage" "$backup"
else
 phase=telegram-polling
 relay_ready=0
 for _ in $(seq 1 20); do
  if probe_auth_health owner-controls-v8 && python3 - "$probe_dir/health.json" <<'PY_HEALTH'
import json,sys
with open(sys.argv[1]) as stream:
    report = json.load(stream)
raise SystemExit(0 if report.get("same_bot_polling") is True else 1)
PY_HEALTH
  then relay_ready=1; break; fi
  sleep 1
 done
 [[ "$relay_ready" == 1 ]] || { echo 'Existing Telegram bot polling did not recover.' >&2; false; }
fi
echo 'Existing Hermes Telegram polling transport and single-click owner approvals installed.'
if [[ -n "$approved_task_id" ]]; then
  echo "CONEALE_NATIVE_PROFILE status=owner_install_required"
else
phase=native-async-continuation
native_profile_attempted=1
runuser -u opc -- env HOME=/home/opc XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus /usr/bin/python3 "$stage/deployment/oracle/install-native-worker-profile.py" --apply
if [[ "$native_gateway_was_active" == 1 ]]; then
 native_user_systemctl is-active --quiet hermes-gateway-oracle.service
 echo 'Native Telegram async task continuation installed, verified and restarted with bounded auto-resume and suppressed reasoning.'
else
 echo 'Native Telegram continuation profile installed and verified; the pre-existing stopped gateway was not started, preserving Telegram polling ownership.'
fi
fi
trap - ERR INT TERM
