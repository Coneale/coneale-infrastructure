#!/usr/bin/env bash
# Apply a tested source-only OAuth update on GCP. No dependency reinstall,
# environment, signing key, database migration, or Nginx changes.
set -Eeuo pipefail
[[ "$(id -u)" == 0 ]] || { echo 'Run on the GCP VM as root.' >&2; exit 1; }
stage="${1:?Supply the staged Hermes OAuth directory}"
live=/opt/hermes-auth/src
unit=hermes-auth.service
[[ -f "$live/server.js" && -f "$stage/server.js" && -f "$stage/interaction-ui.js" && -f "$live/policy.js" && -f "$stage/policy.js" ]] || { echo 'Expected source files missing.' >&2; exit 1; }
pid=$(systemctl show --property=MainPID --value "$unit")
[[ "$pid" =~ ^[1-9][0-9]*$ ]] || { echo 'OAuth service not running; refusing in-place update.' >&2; exit 1; }
node_bin=$(readlink -f "/proc/$pid/exe")
for name in server.js interaction-ui.js pg-adapter.js grant-control.js policy.js; do
  "$node_bin" --check "$stage/$name"
done
backup=$(mktemp -d /var/backups/hermes-auth-ui.XXXXXX)
chmod 700 "$backup"
for name in server.js interaction-ui.js pg-adapter.js grant-control.js policy.js; do
  if [[ -e "$live/$name" ]]; then cp -a "$live/$name" "$backup/$name"; fi
done
wait_health() {
  local expected="$1"
  for _ in $(seq 1 30); do
    if curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:18083/health 2>/dev/null | "$node_bin" -e 'let s="";process.stdin.on("data",c=>s+=c).on("end",()=>{try{let d=JSON.parse(s);if(d.status!=="ok"||(process.argv[1]&&d.revision!==process.argv[1]))process.exitCode=1}catch{process.exitCode=1}})' "$expected"; then
      systemctl is-active --quiet "$unit" && return 0
    fi
    sleep 1
  done
  return 1
}
rollback() {
  trap - ERR
  local status=0
  for name in server.js interaction-ui.js pg-adapter.js grant-control.js policy.js; do
    if [[ -e "$backup/$name" ]]; then cp -a "$backup/$name" "$live/$name" || status=1
    else rm -f -- "$live/$name" || status=1; fi
  done
  systemctl reset-failed "$unit" || status=1
  systemctl restart "$unit" || status=1
  wait_health '' || status=1
  if [[ "$status" == 0 ]]; then echo "Previous OAuth source restored and healthy: $backup" >&2
  else echo "Rollback could not be verified: $backup" >&2; fi
  exit 1
}
trap rollback ERR
for name in server.js interaction-ui.js pg-adapter.js grant-control.js policy.js; do
  install -o root -g hermes-auth -m 0644 "$stage/$name" "$live/$name"
  cmp -s "$stage/$name" "$live/$name"
done
systemctl reset-failed "$unit"
systemctl restart "$unit"
wait_health owner-controls-v10
trap - ERR
echo "Updated OAuth source and confirmed live revision owner-controls-v10. Backup: $backup"
