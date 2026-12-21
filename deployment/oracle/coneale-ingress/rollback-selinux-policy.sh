#!/usr/bin/env bash
set -euo pipefail
if [[ ${EUID} -ne 0 ]]; then echo 'Run with sudo on Oracle.' >&2; exit 1; fi
if [[ $(getenforce) == Enforcing ]]; then
  if semanage port -l -C | grep -E 'coneale_ingress_port_t.*(^|[,[:space:]])18102([,[:space:]]|$)' >/dev/null; then
    semanage port -d -p tcp 18102
  fi
  semanage port -d -p tcp 18083 || true
  semanage port -m -t lirc_port_t -p tcp 8765
  semanage port -m -t soundd_port_t -p tcp 8000
  semodule -r coneale_ingress
fi
echo 'Restored prior SELinux port labels and removed coneale_ingress policy.'
