# Coneale Beeper handoff · 2026-12-15

Local detached base 919eefb. Continuation of doc_1ce10e94bfda4a69 from the supplied checkpoint summary. No live data, messages, grant changes, remote administration, push or deployment. Installed revisions remain unverified. The UI handoff at ~/projects/coneale-ui-handoff.6rZdMM and its PROGRESS.md remain untouched (prior job exit 0, +159/−20).

## Failure and local changes

The owner reported that ChatGPT could not reply to Alok or Jitesh with SIH WINNERS context. No messages were sent. Prior evidence included CLI 0.6.4, eight accounts, working list_chats, three list_messages pages of 100 unique IDs each and SIH search exit 124 after 50 seconds.

- integrations/beeper/cli_executor.py bounds native search to five CLI seconds plus one second of process tolerance, with a 24-second overall search budget. Empty or failed searches can fall back to four 100-row list pages. Contacts use the supported query argument. A nextCursor or next_cursor and CLI help advertising --cursor are both required to continue. Full pages without usable continuation report partial coverage. No chat cursor is inferred from message sortKey. Exact normalized labels rank first, IDs are deduplicated by account, ambiguity and partial reasons are reported before truncation. Verify destination IDs independently, especially for partial or ambiguous results. Interrupts and authorization errors propagate. Existing message before/after semantics are unchanged.
- pai_mcp/integrations.py and pai_mcp/instructions.py clarify scope diagnostics and error propagation. Existing pai_mcp/server.py registers write_integration. For the interactive client only, the owner must authorize beeper:write and reconnect or reauthorize OAuth, refresh tool discovery and verify write_integration and Beeper send_message. Keep Tasks read-only. integrations:write cannot substitute. Confirm recipient and content, use the exact chat_id and optional reply_to parent in that chat, and keep one request_id UUID per logical send. Check history after uncertain outcomes before any retry.
- tests/unit/test_beeper_cli_executor.py and tests/unit/test_mcp_integrations.py cover synthetic fallback, cursors, ambiguity, interruption, authorization, mocked sends/replies, duplicate and uncertain requests, and transfer boundaries. This PROGRESS.md records the handoff.

## Verification and remaining work

24 tests passed across those two modules with pytest and plugin autoload disabled. The standard run hung in asyncio executor shutdown. A temporary local runner capped selector waits at 100 ms while retaining real thread dispatch. git diff --check passed. No installed CLI or live connector acceptance. Verify actual list envelopes and supported paging flags with synthetic CLI fixtures on an authorized worker. If the CLI strips continuation, coverage stops at the first full page. Cancellation of an MCP await does not terminate an already running SSH thread. Verify end-to-end cancellation separately.

Uploads remain capped at 6 MiB raw (8 MiB base64), requests at 10 MiB and results at 9 MiB including JSON. Downloads now check encoded length plus 128 bytes of envelope allowance before encoding. Synthetic 6 MiB success, upload one byte over and download at 6.75 MiB rejection passed. subprocess.run still buffers CLI output before size checks. Large-file streaming remains open. Implement capped incremental reads with termination on overflow, and for larger transfers use owner-scoped expiring artifact IDs with size, digest, access checks and cleanup. No arbitrary paths or URLs.

## Outstanding production items

- Installer 919eefb passed CI. Deployment task_b295e0820f6304cada6a9e3 was cancelled. Do not resubmit.
- Instabox offline again at Dec 15 12:40 UTC heartbeat. Provider SSH is distinct.
- AI gateway 403 Cloudflare 1010, central credential migration and OAuth remain open.
- Reconcile the 13-tool connector and read-only Beeper grant with native inventory. Telegram continuation remains open.
- Portfolio and Coneale motion and visual acceptance, and academic acceptance remain open.
