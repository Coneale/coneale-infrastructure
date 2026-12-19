# Device access policy

Coneale uses one owner-managed device policy for Tailnet peers, enrolled workers, and manually registered external SSH targets. A device being visible in Tailscale does not grant access.

## Access levels

- `blocked`: no remote access, privileged actions, or execution. New and unknown devices start here.
- `restricted`: remote access as the configured non-root identity. Generic elevated SSH is denied. The `limited` privilege profile grants only structured service-restart and package-management operations on enrolled workers; it does not grant an arbitrary root shell.
- `full`: arbitrary direct remote commands are permitted. Elevated remote execution is permitted only when the privilege profile is also `full`.

## Device roles and execution

Access level, device role, execution eligibility, and privilege profile are independent:

- `unassigned`: inventory only; no worker placement.
- `execution`: may claim tasks only when `execution_enabled` is true and the access policy allows it.
- `project`: a project device, not automatically a worker.
- `restricted_device`: a device reachable only under its restricted access policy.
- `control_plane`: permanently blocked from remote SSH and worker placement.

A restricted execution worker is eligible only after it reports `restricted_executor_ready=true`, proving that task execution is isolated from the interactive owner account and its elevated privileges. Until that worker-side isolation is provisioned, restricted devices remain usable as non-root SSH targets but cannot claim worker tasks.

## Inventory

`POST /v1/device-access/refresh` reads the local control-plane `tailscale status --json` output. Tailscale public keys are hashed into stable internal IDs and are not returned. The control-plane's own device is marked `is_self` and is permanently locked. Unknown peers are inserted as blocked. Devices outside the Tailnet are registered explicitly through `POST /v1/device-access/remotes` and also start blocked.

## Enforcement

The policy is checked during placement, task submission, owner approval, and worker task claim. Remote SSH tasks carry the centrally selected access/privilege policy inside the signed worker-admin ticket. The worker enforces that signed policy; the legacy per-target executable-name list is no longer authoritative. SSH identity files and pinned host keys remain mandatory. The Oracle control-plane host identities and addresses are rejected by the remote SSH resolver.

Telegram approval remains the task-consent mechanism for operations that require approval. Device policy decides what the task is allowed to do; approval does not override a blocked device or an insufficient privilege profile.

## Owner UI

Use **Owner Console → Nodes → Tailnet & device access policy** to refresh inventory, assign access level, role, execution eligibility, and privilege profile, or register an external target. Changes are audited. The Oracle control-plane entry is read-only and permanently blocked.
