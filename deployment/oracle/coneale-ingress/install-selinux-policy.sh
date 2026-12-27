#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo 'Run with sudo on Oracle after building the policy artifact on Pi5.' >&2
  exit 1
fi
policy_file=${1:?Usage: install-selinux-policy.sh /path/to/coneale_ingress.pp}
[[ -s "$policy_file" ]] || { echo 'Policy artifact missing or empty.' >&2; exit 1; }
command -v semodule >/dev/null
command -v semanage >/dev/null

if [[ $(getenforce) != Disabled ]]; then
  if ! semodule -l | awk '$1 == "coneale_ingress" { found=1 } END { exit !found }'; then
    semodule -i "$policy_file"
  fi
  for port in 8000 8765 18083 18102; do
    if semanage port -l | awk -v port="$port" '$1 == "coneale_ingress_port_t" { for (i=3; i<=NF; i++) { gsub(/,/, "", $i); if ($i == port) found=1 } } END { exit !found }'; then
      continue
    fi
    if [[ "$port" == 18083 || "$port" == 18102 ]]; then
      # 18083 inherits unreserved_port_t; add an exact exception.
      semanage port -a -t coneale_ingress_port_t -p tcp "$port"
    else
      # These ports have exact existing labels (soundd_port_t and lirc_port_t).
      semanage port -m -t coneale_ingress_port_t -p tcp "$port"
    fi
  done
  for port in 8000 8765 18083 18102; do
    semanage port -l -C | grep -E "coneale_ingress_port_t.*(^|[,[:space:]])${port}([,[:space:]]|$)" >/dev/null || {
      echo "SELinux port labeling verification failed for TCP $port" >&2
      exit 1
    }
  done
  echo 'SELinux allows the Nginx proxy domain to connect to TCP 8000, 8765, 18083 and Gateway compatibility port 18102 only.'
else
  echo 'SELinux is disabled; no policy module or port labels were installed.'
fi
