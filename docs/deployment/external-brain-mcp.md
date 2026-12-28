# External intelligence clients: Hermes MCP

This is a direct tool interface, not an inference proxy. ChatGPT, Claude, Gemini or a local MCP host can supply reasoning while the existing Pi control plane executes tasks. Hermes Agent remains a separate client of the same context index. No AI Gateway key is required.

## Transport and authentication

- Existing loopback: `http://127.0.0.1:8765/mcp` (Streamable HTTP).
- Existing Render relay: `https://ai.bchbenjamin.in/_ingress/http/mcp/mcp`. This depends on Render's **transport**, not on its inference providers; it is not a solution to a Render outage or edge rejection.
- For private desktop/CLI clients, use a separately authenticated Tailscale/SSH transport to the loopback listener. Do not expose it anonymously.
- Claude remote custom connectors support a fixed Authorization header. For ChatGPT, use the supported OAuth client flow or Secure MCP Tunnel with appropriate authentication; do not put a bearer in a URL, turn off authentication or assume account eligibility. OAuth is not implemented by this adapter. Gemini custom MCP availability depends on the account and supported surface.
- Issue a distinct `external-brain` token per client. Do not use the bootstrap admin token. Start with `context:read,nodes:read,terminal:execute`; add `context:write`, `box:read`, `box:execute`, `beeper:read` and `sessions:read` only as explicitly desired. Never grant `tasks:approve` or `nodes:admin` to an external brain. `box:execute` exposes only fixed, read-only health probes; it does not proxy arbitrary commands.
- Example on the Pi (run locally, protect the result):
  `sudo -u pai-api env PAI_DB_PATH=/var/lib/pai-api/control-plane.sqlite3 /opt/personal-ai/.venv/bin/python -m personal_ai_api.cli issue-token --client-id claude-external --client-type external-brain --scopes context:read,nodes:read,terminal:execute,context:write`
- Revocation: use the existing `revoke-client` command. Keep client credentials in the client credential store, never chat or Git.

## Capability and memory policy

Use `client_capabilities`, `list_nodes`, `submit_task` and `get_task`. The owner-bound trusted OAuth client can directly queue ordinary exec and shell operations. Other external clients are limited to fixed health probes without approval; high-impact operations retain independent owner approval. Poll an existing task ID; never repeat a mutation after an ambiguous response.

Use `query_context`, then `read_context_document` with pagination. `remember_context` and `save_workflow_checkpoint` default to `owner_shared`, so concise owner-approved project summaries and workflow state are readable by the same owner's other authorized clients. Set `visibility="client_private"` only for genuinely session-specific notes. The owner has requested standing publication of compact technical project milestones, decisions, commit references, test outcomes, blockers and next actions; agents must write these during substantial work and before handing off, rather than merely offering to save them. `owner_confirmed` remains a client assertion, not an independently authenticated consent record. Content-addressed IDs and per-client provenance preserve attribution. This does not enable bulk export, raw private chat synchronization, arbitrary chat-history access, native MEMORY.md replacement or implicit storage of every conversation. MCP context writes do not push text into an already-open ChatGPT transcript: each reasoning client must query the shared index to retrieve the latest handoff.

Every MCP reasoning client must consult the shared context at task start, read the matching workflow checkpoint, and publish compact owner-shared handoffs at milestones and task completion. Install the supplied shared-context and worker-routing skills or add their guidance to the existing owner-controlled instructions; do not replace Hermes's native memory or history.

Optional integrations use fixed destinations and credentials stored only in protected service configuration. Oracle Beeper is exposed through the scoped CLI executor on the separate Beeper VM, not a Pi-local profile or a Beeper OAuth proxy. `beeper:read` gates the read allowlist; a distinct owner-issued `beeper:write` scope gates write operations. Coneale Tasks remains read-only. The current ChatGPT grant has read only and its connected tool schema exposes 13 tools; the native server advertises additional operations, but this connector's schema is not refreshed automatically by server changes. Do not claim external write access until the client has reauthorized with `beeper:write` and its live tool schema exposes the write path. See [Oracle Beeper integration status](../../integrations/beeper/README.md). `sessions:read` enables native paginated Hermes history reads through the loopback API; reasoning fields are omitted, and messages are not modified. Telegram content is private and readable only for clients explicitly granted this scope. `box:execute` exposes only fixed read-only health commands (`hostname`, `uptime`, `uname -m`, `free -m`).

## Upgrade and acceptance

On the Pi, verify the actual installed repository and service paths, inspect local changes, back up the SQLite database using SQLite's online backup interface and back up the installed source. Apply only the new reviewed tracked files to the existing root-owned /opt/personal-ai checkout, retaining venv, configs, tokens, and systemd units. Do not rerun first-install provisioning. Run tests against a temporary database, then restart personal-ai-api and personal-ai-mcp only. Check active services and the existing ingress policy; no new public API write routes are needed because memory writes pass through authenticated MCP to loopback API.

For the reviewed in-place upgrade on the canonical Pi checkout, run
`sudo bash deployment/install/upgrade-external-brain-mcp.sh` from the repository
root in an interactive terminal. It verifies the microSD-backed database and current services,
creates a SQLite online backup and installed-source archive under
`/var/backups/personal-ai/upgrade-*`, installs only the reviewed Python files,
reuses existing Box/Beeper credentials and the native Hermes API key without printing them, restarts the API
and MCP services (not the node agent), and writes a separate restricted Claude
credential to `~/.config/personal-ai/external-brain/claude.token` with mode
0600. It refuses to overwrite an existing file at that path. This is an
administrative operation; do not run it through a non-interactive shell that
cannot request the sudo password.

Test with a fresh restricted external-brain credential, initially over loopback, then the supported private or public transport: initialize and list tools, client identity, node status, queue hostname and poll the existing task until completed, query a benign indexed document, explicitly approve a synthetic memory record, read it from the separate Hermes client, restart MCP and read again. Verify a read-only client cannot write and an external-brain client cannot self-approve or access a task owned by another client. Test optional integrations using invented search text, not real chat content. Verify Gateway inference is not called during any of these operations. Do not claim a client connection or a live device test until actually observed.

### Recovering a partially completed upgrade

If the optional credential-preparation phase prevents activation, run the upgrade from the synchronized checkout in an interactive Pi terminal:

```bash
sudo bash deployment/install/upgrade-external-brain-mcp.sh --core-only
```

This preserves the existing MCP environment, backs up both the installed source directories and their import symlinks, activates the API and MCP, issues the restricted credential, and checks actual MCP discovery and client identity. It does not configure missing Box, Beeper or Hermes history credentials. The installer reports the failed phase if it stops. It does not claim that all integrations work merely because their tool names are discoverable.

If a restricted token file has already been issued, do not rerun the installer blindly. Verify the live service with the existing credential (as the owner account):

```bash
/opt/personal-ai/.venv/bin/python deployment/install/verify-external-brain-mcp.py ~/.config/personal-ai/external-brain/claude.token
```

Do not use shell tracing (`bash -x`) on credential-handling scripts. Report the failing phase and exit status, not secrets or raw environment files. Configure and test optional integrations separately after the baseline succeeds.


## Terminal task contract

The operation name is not its permission scope. Use the exact supported names:

```json
{"node_id":"pi5","operation":"exec","payload":{"argv":["hostname"],"timeout":10}}
```

```json
{"node_id":"pi5","operation":"shell","payload":{"command":"pwd; ls","timeout":30}}
```

Use service_status or service_restart with payload.service. Timeout is in
seconds (1–120); exec arrays are preferred to legacy quoted argv strings.
Poll get_task using the returned task_id. HTTP 400 for unsupported operations
(such as terminal or terminal:execute) is an input-contract error, not proof
of connectivity failure. HTTP 403 is an authorization error. Never retry
ambiguous mutations or bypass approval gates.

## Review 13 interfaces

`file_transfer` handles bounded resumable binary uploads/downloads with directional
file scopes, using `get_task` for owned results. See [file-transfer.md](file-transfer.md).
`node_registration` distinguishes revoke and confirmed removal; see
[node-lifecycle.md](node-lifecycle.md). `ssh_node_action` manages reviewed SSH-only
registrations without worker enrollment; see [ssh-execution.md](ssh-execution.md).
New tools require actual client schema refresh/discovery; server registration alone
does not prove a cached connector can invoke them. No OAuth scope is broadened.
Terminal task results include a concise shared-handoff reminder; automatic bounded
execution checkpoints remain available. Semantic decisions still require the reasoning
client to publish them. The server cannot inspect or export a client's private reasoning.
