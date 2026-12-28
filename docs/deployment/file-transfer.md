# Resumable binary file transfer

`file_action` remains a small UTF-8 editing interface. Use `file_transfer` for arbitrary
binary/text files. This controller reuses the existing authenticated task queue and
worker user-execution helper; it has no Beeper dependency or new network listener.
Reviewed Beeper transfer patterns (bounded chunks, TTL, checksums, retry identity)
informed the implementation; generic project paths and client bindings are separate.

## Owner-local installation

Install the reviewed node-agent release normally, then run
`bash deployment/install/install-file-transfer.sh` as the workspace owner on each
worker. The installer preserves an existing helper backup. Do not run it on Oracle
or as root. The control-plane installer includes the API/MCP modules; deploying it
does not install worker helpers automatically. No production installation occurred
as part of Review 13. Roll back the worker helper from its timestamped backup and
the control plane through its existing exact-release rollback procedure.

The allowed roots are `~/hermes-workspace` and
`~/projects/personal-ai-infrastructure` on the execution owner account. They must
already exist, with real directories in every ancestor. No client can supply a root
path, SSH key path, hidden component, absolute path, symlink or traversal component.
These roots are an explicit access grant; retain ordinary project authorization.

## Protocol

1. `file_transfer(node_id, "begin", {direction:"upload", root:"workspace",
   path:"project/archive.zip", size:N, sha256:FINAL_SHA256})` returns a task.
2. Poll `get_task` until terminal and inspect exit code and parsed JSON stdout.
   Persist its returned `transfer_id`, acknowledged `offset`, size, checksum and expiry.
3. Upload `chunk` with transfer_id, aligned offset, **4096 raw bytes** base64-encoded,
   and that chunk's SHA-256. The final chunk may be shorter. Request JSON stays under
   8 KiB and the existing API's 32 KiB task-payload limit.
4. `status` returns the next acknowledged upload offset. Identical duplicate chunks
   succeed; conflicting duplicates, gaps and corruption fail. Restarting the worker
   does not discard the SQLite session. A lost task response requires retrieving the
   existing task result, not blindly starting another upload.
5. `finish` requires complete data and the final checksum. It publishes a private
   temporary file atomically without overwriting existing content. A lost final
   acknowledgement is recoverable if the destination has the exact expected bytes.
6. Downloads use `begin` with direction download, root and path. The source is
   snapshotted once to private transfer storage. `read` with aligned offset returns
   base64, checksum, next_offset and eof. Independently verify the reconstructed
   final SHA-256 on the client before trusting the file. `finish` verifies the stored
   snapshot and deletes it. `abort` releases a session without publishing anything.

Limits: **128 MiB/file, 4 sessions/client+node, 16 sessions/worker, one hour TTL**.
Completed sessions retain compact metadata until expiry for acknowledgement retries.
Expired data and interrupted-begin orphan files are cleaned on the next request;
there is no new resident cleanup service. Up to 2 GiB may be occupied before expiry
cleanup. Stop creating sessions if the worker lacks that budget. Filesystem errors
are failures, never evidence of completed delivery. File contents are carried only
in existing protected task payload/results, not audit descriptions or shared memory.

The server injects the authenticated client/user/node binding and file scopes; caller
identity fields are forbidden. Worker state enforces direction-specific permissions
again. A files-only client can retrieve its own task results without terminal scope.
Neither transfer IDs nor SHA-256 values grant access to another client's sessions.
The fixed controller executes as the existing workspace owner; no root or arbitrary
command execution is added. Cancellation uses existing task cancellation; partial
sessions can be resumed after checking status, never silently replay non-idempotent work.

Regression coverage: binary round trips, snapshots, interruption, duplicates, expired
sessions, checksums, quotas, symlinks/traversal, no overwrite, client/node binding,
API scope enforcement, server binding, and real controller subprocesses over isolated
authenticated HTTP. This is worker-local/integration evidence, not deployed production
acceptance or proof that a cached external connector exposes the new tool.
