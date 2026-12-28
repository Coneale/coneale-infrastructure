# SSH nodes and execution workers

Oracle is the orchestration/SSH hub. An existing authorized SSH connection is not
worker enrollment. SSH-only registrations are managed separately from `nodes` and
never appear in automatic placement. Pi5 is not a mandatory jump host. Do not use
AWARESPAN for Coneale development or resurrect retired GCP resources.

## Reviewed devices

`GET /v1/ssh-nodes/candidates` lists names from the existing owner-managed
`/etc/personal-ai/remote-ssh-targets.json`, after its existing file, identity and pinned
known_hosts validation. It is not a network scan and never accepts uploaded keys or
caller-controlled hosts/options. A known Tailnet peer or arbitrary SSH alias alone
is not sufficient; an administrator must first review its fixed target configuration
on the actual SSH executor. Do not weaken host-key verification to make discovery pass.
Old Tailnet/device-access policy was inspected; only compatible inventory/policy
concepts were ported, without importing its conflicting placement/Lightning changes.

The owner Nodes page supports registration, editing, enabling/disabling, fixed
connectivity validation and separately confirmed removal. API:

- `GET /v1/ssh-nodes` (nodes:read), filtered to the client's assigned targets.
- `PUT /v1/ssh-nodes/{target}` (nodes:admin): label, policy
  read_only/operator/admin, enabled and allowed_client_ids. Default is disabled.
- `POST /v1/ssh-nodes/{target}/validate` (nodes:admin): fixed bounded `uname -m`
  probe, using the existing SSH policy and pinned host key. Success means this
  controller identity reached the target; it does not mean an agent is enrolled.
- `POST /v1/ssh-nodes/{target}/remove` with confirm_target (nodes:admin).

`ssh_node_action` exposes the same lifecycle in MCP. `list_nodes` includes a distinct
ssh_nodes collection for compatibility with cached inventories. Management never
copies keys or expands configured privilege ceilings. External-brain clients cannot
grant themselves nodes:admin; owner management uses the existing owner console.

Execution still uses the existing approved `remote_ssh_admin` path on the configured
executor with literal arguments and its signed approval/temporary-policy checks.
Registration policy adds a client allowlist, privilege ceiling and disable switch;
it does not substitute for command authorization or an independent privileged approval.
If the controller cannot access the existing target registry/key under its service
identity, validation reports failure. Administrator provisioning through the established
mechanism is required; no key copying or automatic privilege expansion occurs.

Removing a registration does not remove the underlying administrator-owned SSH
configuration, revoke SSH keys, terminate services or erase the device. Existing
independently granted owner SSH policies remain separate. See node-lifecycle.md for
execution-worker credential revocation versus permanent registry removal.
