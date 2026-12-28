# Execution node access and registry removal

Owner console Nodes has two distinct operations. Both require owner nodes:admin,
CSRF-protected console access and backend enforcement. Neither sends device shutdown
or erase commands.

- **Revoke access**: POST /v1/nodes/{id}/revoke invalidates the enrollment credential
  and heartbeat, retains the registry record, revokes browser consent records,
  disables schedules and cancels not-yet-running queued/approval tasks.
- **Permanently remove node**: POST /v1/nodes/{id}/remove with
  `{"confirm_node_id":"exact-id"}` does the above and deletes the registry row,
  metrics and browser-session metadata. Historical tasks/logs, disabled schedules
  and the tamper-evident audit chain retain their original node references for
  diagnosis, rather than silently rewriting history. Removal is atomic.

Active running/cancelling jobs block both actions until cancellation/completion is
verified. Pi5, primary_worker, all recognized control-plane identities/roles and
metadata explicitly marked pinned/essential are protected in the backend, not just
hidden in the UI. Provider-managed Lightning retirement is blocked for separate
review so a billing deadline/watchdog cannot be accidentally discarded.

Legacy DELETE /v1/nodes/{id} remains a deprecated **revoke-only** compatibility route;
it never claims permanent deletion. MCP node_registration exposes the same explicit
actions and scopes. Audit operations distinguish nodes:revoke from nodes:remove.
No production node was removed during implementation. Registry removal is permanent;
use the established protected database backup/restore process for rollback, and never
restore a stale database over newer writes. Re-enrollment is a separately authorized
operation and is not performed automatically.
