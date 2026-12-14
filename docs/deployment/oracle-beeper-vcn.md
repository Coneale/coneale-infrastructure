# Oracle Beeper private VCN connection

The Oracle Hermes controller is `10.0.1.42`; the separate Ubuntu Beeper VM is
`10.0.1.152` (`ubuntu`, host label `coneale-tasks`). The Raspberry Pi is not a
messaging intermediary. Beeper remains on its existing VM and the official CLI
uses the existing `coneale-tasks` target at `http://127.0.0.1:23374`.

## Live integration path

The central MCP integration uses the fixed, restricted CLI executor on the
Beeper VM. It accepts structured operation arguments, maps them to fixed CLI
argv, and uses a dedicated forced-command SSH adapter; it does not provide a
shell, profile access, arbitrary forwarding, or credential retrieval. Keep the
controller's SSH host-key verification enabled. Do not install or configure a
Pi-local Beeper client, repeat Beeper OAuth, log out the Oracle profile, or copy
Coneale Tasks credentials.

The authenticated external MCP read path was verified on 2026-12-14: account
listing, chat search, message retrieval, three 100-message pages (300 unique
messages), and download of one 52,244-byte attachment using its `mxc://`
attachment `id`. The live external ChatGPT grant currently has `beeper:read`
only. Native and external write authorization must remain a separate explicit
scope; no message has been sent as a test without a permitted self-chat or
owner-selected destination. Coneale Tasks remains read-only.

The MCP attachment route currently caps individual transfers at 6 MiB. The
CLI/API advertises a larger upstream upload ceiling, but that is not the same
as verified support through this bounded MCP adapter. Do not route large files
through a base64 tool call; use a separately reviewed streaming transfer path.

## Pagination

The installed CLI accepts `before_cursor` and `after_cursor`, but its current
page result omits the continuation envelope and its upstream issue documents
that the CLI labels identifiers as cursors while passing API cursor values.
Coneale therefore returns the first/last message `sortKey` as
`oldest_cursor`/`newest_cursor`. Pass the oldest sort key as `before_cursor` to
retrieve older messages. Do not infer `hasMore` from the page size alone or
claim complete history until an empty page is reached.

## Recheck and recovery

1. Call authenticated MCP `list_integrations`; verify Beeper's `configured`,
   `status`, operations, and the caller's actual scopes.
2. Call `read_integration` for `get_accounts`, then `search_chats`,
   `list_messages` with a bounded page, and (where requested) `get_message`.
3. Download media using the message attachment `id` (`mxc://`), never a host
   local `srcURL` such as `file://...`.
4. Only test a write to an owner-selected self-chat or expressly authorized
   destination. Verify the resulting message by fetching it from conversation
   history. A timeout is ambiguous and must not cause an automatic resend.

If the executor reports unauthorized, preserve the profile and report the
sanitized failure. Do not repeat browser OAuth, log out, re-enroll, or borrow
another application's token. The Pi's Tailscale SSH path may require the
existing tailnet's one-time owner check; this is separate from Beeper account
authentication. The production connector has its own approved host route.

References: [official Beeper CLI](https://github.com/beeper/cli),
[CLI cursor issue #39](https://github.com/beeper/cli/issues/39), and the
[Desktop API upload reference](https://developers.beeper.com/desktop-api-reference/typescript/resources/assets/methods/upload/).
