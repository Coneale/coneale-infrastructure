# Oracle Beeper CLI integration

Oracle Beeper is the authoritative messaging source. Coneale calls the installed official Beeper CLI on the Beeper VM through a forced-command SSH adapter. The CLI itself runs locally on `coneale-tasks` and uses the existing `coneale-tasks` target session. No separate Beeper MCP server or new upstream token is required by this design.

## Current verified state

- Beeper VM: Ubuntu, `ubuntu@10.0.1.152`; public/Tailscale access from Pi5 was used only for administration and direct acceptance checks.
- Target: `coneale-tasks`; endpoint `http://127.0.0.1:23374`.
- Beeper Server: 4.3.386. Beeper CLI: official 0.6.4.
- `beeper auth status --json` reported authenticated for this target; `accounts list --json` returned eight accounts.
- A read-only `chats list` and `messages list` call succeeded against the existing profile. No sign-in, logout, account removal, or profile reset was performed.
- The production external MCP still reported `configured=false` when last checked. The new restricted CLI adapter is staged in source and must not be described as deployed until the approved release passes live tests.

## Authorization model

- Coneale `beeper:read` allows account and contact details, chat listing/search/details, paginated messages, message details/context, and bounded attachment downloads.
- Coneale `beeper:write` separately allows starting chats, sending/replying, uploading files, reactions, edits, and ordinary archive/pin/mute/read/priority actions. Native Coneale's grant and each external client's grant remain independent. Account/profile/authentication changes and message/chat deletion are excluded.
- Coneale Tasks receives read-only message access and must not receive `beeper:write`.
- Each write has a UUID request ID. A durable operation record prevents automatic replay after an uncertain timeout. Resolve uncertainty by checking the conversation before another send.
- The controller's SSH identity must be dedicated and server-side restricted to the JSON CLI adapter. It must not allow a shell, port forwarding, profile management, account changes, or credential reads. Host-key verification is mandatory.
- The adapter uses fixed destination, target, argv mapping, strict JSON input, size/time limits, and sanitized errors. It does not log message bodies or attachment URLs.

## CLI operations

The supported command inventory was inspected with `beeper man --json` and command-specific `--help` on the installed 0.6.4 CLI. Global flags follow the command path, for example `beeper accounts list --target=coneale-tasks --json --read-only`; placing `--target` before `accounts list` is invalid and caused the observed timeout. The adapter maps structured requests to fixed argv and never invokes a shell. Group chat IDs are valid targets for reading, replying, and attachments. The shared skill at `pai_mcp/shared_skills/beeper-cli/SKILL.md` documents client-facing routes and recipient disambiguation.

Read operations use a bounded 75-second Beeper CLI timeout, 80-second CLI-process ceiling, and 90-second controller SSH ceiling. Writes retain their existing 55/60/70-second limits and idempotency behavior. This accommodates observed slow authenticated reads without leaving requests unbounded. A timeout is reported as incomplete; it must not be treated as a successful retrieval or used to automatically replay a write.

The CLI uses its existing target session. If an operation returns unauthorized, do not repeat OAuth, log out, re-enroll, or copy another application's credential. Report the sanitized authorization result for owner review.

## Verification before production use

1. Confirm the dedicated adapter key and pinned known-host entry are installed with restrictive permissions.
2. Run unit tests for schema validation, fixed SSH destination, scope separation, file bounds, idempotency, timeouts, and sanitization.
3. Deploy only through the owner-approved release mechanism.
4. Call authenticated MCP `list_integrations`, then test account listing, chat search, and bounded message retrieval.
5. Test a write only to a user-selected self-chat or expressly authorized destination; verify the returned message ID in chat history.
6. Verify a read-only client cannot send and that Coneale Tasks still cannot invoke writes.

Official references: [Beeper CLI](https://github.com/beeper/cli), [Beeper Desktop API authentication](https://developers.beeper.com/desktop-api/auth/), [Beeper MCP](https://developers.beeper.com/desktop-api/mcp/).
