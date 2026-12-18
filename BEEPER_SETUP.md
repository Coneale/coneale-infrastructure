# Beeper setup

Use a client registered through the supported Coneale OAuth flow. Check for `beeper:read` and grant `beeper:write` only when approved. Keep any separate Coneale Tasks connection read-only. Discover the Beeper integration before invoking its approved actions.

## Authorized messaging & reply acceptance

Use an approved self-chat (`beeper:write` required). Send unique synthetic text, read it back, reply to its `message_id` via `reply_to`, and verify the returned reply relationship.

## Resumable, SHA-256-verified artifact transfers

Both uploads and downloads are bounded to `6 MiB` (`6,291,456` bytes), owner-scoped by authenticated `client_id`, and automatically expire/clean up:

- **Download (`beeper:read`)**:
  1. `read_integration("beeper", "stage_attachment", {"url": "mxc://...", "chunk_size": 262144})` stages the media on the Beeper VM, returns `artifact_id`, `byte_length`, `sha256`, `total_chunks`, and `expires_at`.
  2. `read_integration("beeper", "read_artifact_chunk", {"artifact_id": "...", "chunk_index": 0})` retrieves each chunk with per-chunk and full-file SHA-256 verification.
  3. `read_integration("beeper", "cleanup_artifact", {"artifact_id": "..."})` removes staged files early (expired artifacts are purged automatically).
- **Resumable upload & delivery (`beeper:write`)**:
  1. `write_integration("beeper", "begin_artifact_upload", {"filename": "...", "mime_type": "...", "total_bytes": N, "sha256": "<64-hex>", "request_id": "<uuid>"})` starts or resumes an upload session (replaying the same `request_id` returns `received_chunks` and `missing_chunks`).
  2. `write_integration("beeper", "upload_artifact_chunk", {"artifact_id": "...", "chunk_index": i, "content_base64": "...", "chunk_sha256": "<64-hex>"})` uploads each chunk; full-file assembly verifies `total_bytes` and `sha256` before marking `ready`.
  3. `write_integration("beeper", "send_artifact", {"artifact_id": "...", "chat_id": "...", "caption": "...", "reply_to": "...", "request_id": "<uuid>"})` re-verifies SHA-256 on disk, delivers idempotently, and cleans up staged bytes.

The supported production route uses the dedicated Beeper VM's authenticated CLI/REST profile over Oracle's restricted VCN connection. Preserve profile state during executor upgrades. If a write times out after submission, inspect chat history before retrying and reuse the same `request_id`.
