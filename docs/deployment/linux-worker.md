# Enroll a Linux laptop as an execution worker

The laptop uses the existing outbound-poll node agent, not a second control plane.
The API remains on the Pi; the laptop reaches the existing GCP relay through
Tailscale. No public enrollment endpoint, inbound SSH, or Windows support is
required. Use a distinct node ID and normal Linux user.

1. On the Pi, from the updated checkout, issue a node-specific credential in
   your local terminal. The command below is for the known Fedora laptop; change
   hostname, address and RAM if necessary. Do not paste the credential into a
   chat or save it in shell history.

       cd ~/personal-ai-infrastructure
       sudo -u pai-api env PYTHONPATH=/opt/personal-ai PAI_DB_PATH=/var/lib/pai-api/control-plane.sqlite3 /opt/personal-ai/.venv/bin/python - laptop-linux --hostname lenovo-flex-5i --architecture x86_64 --ram-mb 8192 --tailscale-ip 100.92.30.35 < deployment/install/provision-linux-node.py

2. On the laptop, connect Tailscale and use the normal desktop account.
   Install Git/Python (with venv) if missing, clone the repository, then run:

       git clone -b main https://github.com/Coneale/coneale-infrastructure.git ~/personal-ai-infrastructure
       cd ~/personal-ai-infrastructure
       bash deployment/install/enroll-linux-worker.sh laptop-linux

   Paste the credential into the installer's hidden prompt. The node agent
   authenticates its heartbeat before enabling its user service. The credential
   is stored mode 0600; execution runs as the logged-in Linux account.

3. Verify `systemctl --user status personal-ai-worker.service` and ask a
   connected brain to list nodes and execute `hostname` on laptop-linux.
   The laptop must be awake and connected. Optionally enable user-service
   persistence after logout using `loginctl enable-linger "$(id -un)"`.

To stop access immediately on the laptop, run
`systemctl --user disable --now personal-ai-worker.service`. For permanent
revocation, use the existing owner-admin node revocation endpoint on the Pi.
Provisioning refuses to overwrite an existing node ID. No root execution
permissions are granted to the laptop worker.
