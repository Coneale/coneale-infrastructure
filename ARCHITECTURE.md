# Architecture Specification

## 1. Architectural philosophy

The system separates model inference from personal state and uses a central control plane with edge execution.

- External models receive only prompt context explicitly sent by the agent.
- The AI Gateway is a separate inference-only service.
- Personal AI owns client authentication, scopes, approvals, task state, context indexing, node registry and audit.
- Nodes initiate outbound requests and poll the API; no inbound node listener is required.

## 2. Two isolated layers

Layer 1 — AI Gateway: https://ai.bchbenjamin.in
- Independent inference router and provider gateway.
- OpenAI-compatible endpoints under /codex/v1.
- Authenticates inference clients only.
- No access to Personal AI API, personal files, nodes, databases or memory.

Layer 2 — Coneale Personal AI (product identity; upstream Hermes Agent runtime retained):
- `https://hermes.bchbenjamin.in` remains an existing compatibility hostname.
- `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp` remains the externally registered authenticated MCP URL; its Coneale route currently terminates at Oracle's dedicated Cloudflare Tunnel.
- Oracle `hermes-network-vnic` (`10.0.1.42`) is authoritative for orchestration, API/MCP, OAuth and persistent task/context state.
- Oracle Beeper `10.0.1.152` is a separate integration host reached over the private VCN, not through the Pi. Coneale invokes its official CLI through a forced-command SSH adapter; no Beeper shell or credential API is exposed through MCP.
- The Pi (`100.73.46.31`) is an optional execution worker with the existing Wayland desktop, browser profile, hardware telemetry and KDE Connect.
- Coneale's dedicated Cloudflare Tunnel terminates on Oracle. GCP retains the separate AI Gateway and portfolio routes; it is not in Coneale's MCP/OAuth ingress path. Personal context credentials are not sent to the inference-only gateway.

## 3. Control plane and MCP

The FastAPI service runs as pai-api and authenticates clients, checks scopes, creates tasks, manages approvals, records audit events and exposes indexed context. After the Oracle cutover, the single-writer SQLite database is `/var/lib/pai-api/control-plane.sqlite3` on the Oracle boot volume, owned by `pai-api` with mode 0600. The Raspberry Pi is a worker and its microSD-backed local state is separate; its external SSD remains optional. The `pai-mcp` identity cannot read the control-plane database. The separate indexer client reads approved user files and submits documents with a context:write-only token.

The MCP server uses the official Python MCP SDK and exposes owner-scoped device tools:
- Each HTTP MCP request must carry an API-issued Bearer token.
- The adapter validates and forwards that same token to the Personal AI API.
- It forwards authorized tasks to registered node agents; it does not execute device commands on the controller itself.
- stdio mode uses a client-scoped token from its environment.

## 4. Node agent execution model

Each managed node runs a dedicated unprivileged pai-agent daemon.
1. The daemon stores its node credential under /var/lib/pai-agent; task processes cannot read that directory.
2. The daemon sends heartbeats and polls the API for queued tasks.
3. Normal command execution uses argv and shell=False.
4. Explicit shell and sensitive commands require a separate approval before dispatch.
5. The daemon uses a root-owned helper to execute approved user tasks as bchbenjamin or restart allowlisted system services. It never exposes arbitrary root execution.
6. The task process runs as bchbenjamin and can access the user's ordinary files; it is not granted root.
7. Results are first persisted under /var/lib/pai-agent/pending-results, then returned to the API. The spool retries after API restarts.
8. Audit summaries are recorded without logging command output.

## 5. Oracle and worker placement

Oracle `hermes-network-vnic` is the Coneale control plane and runs the upstream Hermes Agent runtime. Its API, MCP and OAuth services use a single-writer database on the Oracle boot volume. Its low-memory environment is production-only; source builds and heavy tests run on development workers/CI. The Oracle Hermes gateway unit is active, but its unit description states Telegram polling is held for cutover; do not infer that incoming Telegram polling is active without checking the effective gateway configuration and poller state.

The Raspberry Pi remains a registered worker and the current graphical desktop node. It is not required for Oracle-to-Beeper connectivity. The central integration connects to the Ubuntu Beeper VM (`10.0.1.152`) on the private VCN using a dedicated forced-command key and the existing `coneale-tasks` CLI target. The live integration reports ready; authenticated account listing and message reads were verified. Read and write scopes remain separate, and the current ChatGPT grant has read only. Attachment download is bounded to 6 MiB per item. See `docs/deployment/oracle-beeper-vcn.md` for the current route and limits.

The project identity is Coneale (Cognitive Orchestration Network for Execution, Automation, Learning and Expansion). Existing `hermes.*` hosts, `hermes_session` cookies, upstream Hermes Agent paths and Beeper profile/service identifiers remain compatibility names until their owners authorize and verify their replacements.

## Review13 boundaries

```mermaid
flowchart LR
  Client[Authorized owner / MCP client] --> API[Oracle API: scopes, registry, audit, task ownership]
  API --> Queue[Existing durable task queue]
  Queue --> Worker[Enrolled execution worker]
  Worker --> Files[Owner-context chunk controller: allowed roots / private transfer state]
  API --> SSH[SSH-only policy registrations]
  SSH --> Reviewed[Existing reviewed SSH targets and independent approvals]
  API --> Context[Owner-shared project summaries / revisioned checkpoints]
```

SSH-only registrations never enroll workers. Registry removal never erases devices.
Binary file transport is independent of Beeper. Shared context requires explicit client
retrieval; it does not inject into an open ChatGPT conversation. Native reasoning and
external clients consume the same authoritative API with their actual identity grants.
