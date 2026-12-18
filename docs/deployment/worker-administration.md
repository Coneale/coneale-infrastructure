# Privileged worker administration
The existing user-level exec/shell and root-owned helper restrictions remain.
The new admin_exec operation supports exact absolute executable argv and a
1–110 second timeout, including arbitrary owner-approved root commands.
package_manage supports install, upgrade and exact removal of named Debian
packages. Both require terminal:execute, services:manage and independent
owner approval, even for trusted clients. No raw credentials in requests.

The controller signs only a running, approved task. Ed25519 tickets bind the
worker ID, task ID, operation, exact payload and expiry. A separately installed
root-owned helper verifies the signature against its provisioned public key,
then launches the reviewed operation through the system service manager.
Root-only receipts prevent replay. If a result times out, inspect the existing
receipt and actual state; never assume failure means no change occurred.

## Provisioning (owner administrator, once)
Use an exact clean reviewed main checkout. On the Oracle controller run
deployment/install/provision-worker-admin.py controller in a local root
terminal; it generates/reuses the protected signing key and exports only the
public PEM. Install the reviewed control-plane release via the existing
approval mechanism. Transfer only worker-admin-public.pem to the worker.
On Pi5 run deployment/install/provision-worker-admin.py worker with
--node-id pi5 and --public-key pointing to that PEM in a local root terminal.
The installer backs up the worker files, updates only named components,
restarts active supported worker services and restores files on failure.
Never provision an execution helper on the Oracle control plane. The current
installer targets the existing root-managed Linux Pi service units; other
worker configurations require a reviewed installer for their service model.
Do not grant the ordinary execution identity passwordless unrestricted root.

## `remote_ssh_admin` (owner-approved SSH administration)
`remote_ssh_admin` runs structured non-shell commands against an owner-configured target defined on the worker in `/etc/personal-ai/remote-ssh-targets.json` (root-owned, mode `0600`–`0644`):
- Payload: `{"target": "<name>", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": true, "timeout": 30}`. Caller-supplied hosts, users, SSH keys, or arbitrary SSH options (`ProxyCommand`, `StrictHostKeyChecking=no`, etc.) are rejected.
- Shell interpreters (`sh`, `bash`, `python3`, etc.), privilege escalators (`sudo`, `su`), and shell metacharacters/substitutions are rejected.
- `pai-worker-admin` verifies `version: 2` Ed25519 owner approval tickets binding `task_id`, `node_id`, `client_id`, `user_identity`, `payload`, `command_digest`, `approval_reason`, `approval_consequences`, `approval_digest`, and `expires`, claims a single-use receipt, drops privileges to the configured `local_user` via `runuser`, and invokes `/usr/bin/ssh` with `BatchMode=yes`, `IdentitiesOnly=yes`, `StrictHostKeyChecking=yes`, `UserKnownHostsFile=<pinned>`, `GlobalKnownHostsFile=/dev/null`, `ForwardAgent=no`, `ProxyCommand=none`, and `-F /dev/null`.

### Remote target provisioning (owner local root on worker, e.g. `pi5`)
1. Run `sudo python3 deployment/install/provision-worker-admin.py worker --node-id pi5 --public-key /etc/personal-ai/worker-admin-public.pem`.
2. Verify host key is already pinned (`ssh-keygen -F 129.225.123.226 -f /home/bchbenjamin/.ssh/known_hosts`).
3. Install `/etc/personal-ai/remote-ssh-targets.json` (`root:root`, mode `0600`):
```json
{
  "version": 1,
  "targets": {
    "awarespan-training": {
      "host": "129.225.123.226",
      "port": 22,
      "remote_user": "ubuntu",
      "local_user": "bchbenjamin",
      "identity_file": "/home/bchbenjamin/.ssh/awarespan_oci_training",
      "known_hosts_file": "/home/bchbenjamin/.ssh/known_hosts",
      "connect_timeout": 10,
      "allow_privileged": true,
      "allowed_commands": ["wipefs", "blkid", "fdisk", "lsblk", "df", "findmnt", "stat", "uname", "hostname", "systemctl"]
    }
  }
}
```

## Acceptance (not established by local tests)
Check `worker_admin_ready` on the actual heartbeat, then submit an independently
approved `admin_exec` task for `/usr/bin/id -u`, timeout 10; verify output `0`.
Submit `package_manage` `{"action":"remove","packages":["firefox"]}` and approve
the exact operation. Verify `dpkg-query` reports Firefox no longer installed.
No autoremove or purge is used. Never blindly repeat an uncertain operation.
For `remote_ssh_admin` live AWARESPAN acceptance, run only read-only checks (`wipefs -n /dev/sdb`, `blkid -p /dev/sdb`, `fdisk -l /dev/sdb`) via `pi5`, verify output/hostname/disk identity, and do not modify `/dev/sdb`.
