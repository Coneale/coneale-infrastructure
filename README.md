# Coneale Personal AI Infrastructure

Canonical repository for Coneale (Cognitive Orchestration Network for Execution, Automation, Learning and Expansion): the owner's personal-agent control plane, node execution, MCP integration and deployment. Hermes Agent remains an upstream runtime and is not being fork-renamed.

## Architecture

The design has two isolated layers:

1. **AI Gateway — https://ai.bchbenjamin.in**: model inference and provider routing only. It has no access to personal files, credentials, messages, memory, devices or node-management APIs.
2. **Coneale Personal AI — Layer 2**:
   - `https://hermes.bchbenjamin.in`: existing web frontend compatibility hostname; a new Coneale hostname is not active yet.
   - `https://relay-gcp.bchbenjamin.in/pi/api/`: authenticated API/control-plane relay.
   - `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp`: OAuth-authenticated MCP Streamable HTTP relay.

Oracle VM `hermes-network-vnic` (`10.0.1.42`) is the authoritative Coneale control plane, running the upstream Hermes Agent orchestration runtime. It owns the API/MCP services, OAuth authorization service, persistent control-plane database, credentials and task queue. The dedicated Cloudflare Tunnel for Coneale terminates on Oracle; the legacy `relay-gcp.bchbenjamin.in` OAuth/MCP hostname remains stable for existing clients. GCP retains the independent AI Gateway and portfolio services. The Raspberry Pi (`100.73.46.31`) is an independently optional execution/desktop/hardware worker and is not an intermediary for Oracle Beeper. Oracle Beeper (`10.0.1.152`) is reached by the restricted CLI executor over the private VCN. Authenticated MCP account listing, three-page history retrieval and a small attachment download were verified; the current ChatGPT grant is read-only.

The API and MCP adapter do not route personal context to the AI Gateway. Nodes call the gateway for inference independently; the gateway cannot initiate calls into Layer 2.

## Runtime components

| Component | Implementation |
|---|---|
| Personal AI API | FastAPI, personal-ai-api/ |
| Persistence | SQLite with WAL; tokens stored as SHA-256 hashes |
| Authentication | Per-client bearer tokens and per-node credentials |
| Authorization | Central scopes in control-plane/authorization/scopes.py |
| Task queue | Persistent outbound-poll queue; nodes need no inbound port |
| Node agent | Unprivileged Python daemon in node-agent/ |
| Privileged helper | Fixed systemd service allowlist only; no arbitrary root shell |
| Audit | Persistent append-only SHA-256 hash chain |
| Context | Explicitly indexed text documents, queried through scoped API |
| MCP | Official Python MCP SDK in pai_mcp/; stdio and Streamable HTTP |
| Existing integrations | Beeper Server runs on the dedicated Oracle Beeper VM; computer-use-linux and Wayland desktop access remain on the Pi worker. |

## API surface

All endpoints except /health require authentication unless they are explicitly node-enrollment endpoints.

| Method | Path | Purpose |
|---|---|---|
| GET | /health | Liveness |
| GET | /v1/auth/me | Validate token and inspect its client/scopes |
| GET | /v1/nodes | List nodes and online/offline status |
| GET | /v1/nodes/{node_id} | Node details |
| DELETE | /v1/nodes/{node_id} | Revoke a node credential (nodes:admin) |
| POST | /v1/nodes/register | Enroll a node using X-Node-Enrollment-Token |
| POST | /v1/nodes/{node_id}/heartbeat | Node-authenticated heartbeat |
| POST | /v1/nodes/{node_id}/tasks/next | Outbound task polling |
| POST | /v1/nodes/{node_id}/tasks/{task_id}/result | Node result report |
| POST | /v1/tasks | Submit a scoped task |
| GET | /v1/tasks/{task_id} | Retrieve task state/result |
| GET | /v1/tasks/pending-approval | List tasks awaiting approval (tasks:approve) |
| POST | /v1/tasks/{task_id}/approve | Approve a high-impact task |
| POST | /v1/context/index | Add a document with context:write |
| POST | /v1/context/query | Search indexed context |
| POST | /v1/context/remember | Save owner-confirmed shared context with client provenance |
| GET | /v1/context/documents/{document_id} | Read a paginated indexed record |

Supported task operations: exec, shell, service_status, and service_restart. Ordinary exec and shell tasks are preauthorized for the owner-bound trusted OAuth client; other clients and high-impact operations retain approval requirements. Beeper and computer-use remain first-class Coneale integrations; the node agent does not impersonate or replace their upstream MCP servers.

## Security model

- Client tokens are random, stored as SHA-256 hashes, scoped independently and revocable.
- The API database belongs to the dedicated pai-api account; MCP and node-agent processes cannot read it.
- The initial admin token is stored root-only at /etc/personal-ai/admin-token; task processes cannot read it.
- Context indexing uses a separate context:write token and an explicit root allowlist.
- Node tokens are random, stored as hashes and returned only once at enrollment.
- The daemon runs as a dedicated pai-agent account; task processes run as bchbenjamin through the fixed helper, never as root.
- Normal command execution uses argv with shell=False. The owner-bound trusted client can also run ordinary shell tasks; sensitive operations and root escalation remain protected. See the [trusted execution policy](docs/security/trusted-chatgpt-execution.md).
- The root-owned helper accepts only fixed systemd actions or execution as the normal bchbenjamin user. It is not a general-purpose root command runner; node credentials remain inaccessible to task processes.
- MCP HTTP requests must carry an API-issued Bearer token. MCP forwards that token to the API; authorization is not duplicated in the adapter.
- Audit events are hash-chained and persisted with the operational database.
- Essential control-plane state belongs on the Oracle boot volume; the Pi's microSD contains its local worker state and the removable SSD is optional bulk storage.
- No unauthenticated public MCP endpoint is supported.

## Development on Pi5 or Codespaces

Create a Python virtual environment, install requirements.txt, set PAI_DB_PATH to a local development SQLite file and set PAI_BOOTSTRAP_TOKEN to a random secret. Run the API with:

    uvicorn personal_ai_api.server.app:app --host 127.0.0.1 --port 8000

In another terminal, set PAI_API_URL=http://127.0.0.1:8000, PAI_MCP_TRANSPORT=streamable-http, PAI_MCP_HOST=127.0.0.1 and PAI_MCP_PORT=8765, then run:

    python -m pai_mcp.server

For local stdio MCP, set PAI_API_TOKEN to a client-scoped token and use PAI_MCP_TRANSPORT=stdio.

Issue production client tokens through the pai-api account:

    sudo -u pai-api env PAI_DB_PATH=/var/lib/pai-api/control-plane.sqlite3 /opt/personal-ai/.venv/bin/python -m personal_ai_api.cli issue-token --client-id coneale-agent --client-type hermes --user owner --scopes context:read,nodes:read,files:read,terminal:execute,services:manage

Issue a separate context-index token with only context:write:

    sudo -u pai-api env PAI_DB_PATH=/var/lib/pai-api/control-plane.sqlite3 /opt/personal-ai/.venv/bin/python -m personal_ai_api.cli issue-token --client-id context-indexer --client-type indexer --user owner --scopes context:write

Save it mode 0600 at ~/.config/personal-ai/context-index-token, then index approved text files:

    PAI_API_URL=http://127.0.0.1:8000 PAI_CONTEXT_INDEX_ROOTS="$HOME/Documents" /opt/personal-ai/.venv/bin/python -m personal_ai_api.cli index-path --path "$HOME/Documents"

The indexer reads files as the user and submits documents to the API; it does not need direct database access.

Run local tests:

    pytest -q tests/unit tests/security
    pytest -q

External live-service tests are opt-in with PAI_RUN_EXTERNAL_INTEGRATION=1.

## Raspberry Pi deployment

The Pi's permanent boot drive is the 64 GB microSD. The 256 GB OSC SSD at `/mnt/pi_data` is optional bulk storage; its absence must not stop core Personal AI services. The control-plane DB is `/var/lib/pai-api/control-plane.sqlite3`.

After checking current Pi services and ensuring any existing state is recovered, run as bchbenjamin:

    bash deployment/install/install-personal-ai.sh

The script installs API, MCP and node-agent systemd services, a restricted systemd helper and private database storage. It does not format or repartition any drive. Review docs/deployment/pi5-runbook.md before deployment.

## Repository map

- control-plane/: persistence, authentication, scopes, node registry and audit.
- personal-ai-api/: FastAPI routes and administrative CLI.
- node-agent/: outbound node daemon and command/service execution.
- pai_mcp/: official MCP SDK adapter.
- integrations/: AI Gateway, Hermes, Beeper, Morphic, Box and computer-use references.
- nodes/: node specifications and provisioning scripts.
- deployment/: systemd, installation, restricted helper, backup, upgrade and rollback.
- docs/: architecture decisions, threat model and operational runbooks.
- tests/: unit, integration and security checks.

## Deployment and recovery — start here

- [Current configuration, live-verification limits and reboot checks](docs/deployment/current-state.md)
- [Pi deployment and recovery](docs/deployment/pi5-runbook.md)
- [Enroll a Linux laptop or other Linux worker](docs/deployment/linux-worker.md)
- [Pi resource policy: Chrome, Beeper and AWARESPAN](docs/deployment/pi-resource-policy.md)
- [Beeper headless integration and rollback](integrations/beeper/README.md)
- [External-brain MCP and client setup](docs/deployment/external-brain-mcp.md)
- [Managed Linux browser control and cleanup](docs/deployment/browser-control.md)
- [Private Nogon knowledge index](integrations/knowledge/README.md)
- [Shared capabilities, dependencies and skills](docs/deployment/shared-capabilities.md)
- [Client provisioning](deployment/clients/README.md)
- [Oracle migration: portable core installer, backups, cutover and rollback](docs/deployment/oracle-migration.md)
- [SSD-less Pi recovery and credential restoration](docs/deployment/ssdless-recovery.md)
- [Native Termux Redmi inference node](nodes/redmi/README.md)

The deployed MCP exposes 13 tools. Authenticated ChatGPT discovery, ordinary terminal execution, and Beeper account retrieval have been independently verified. Full reboot acceptance and Linux laptop enrollment remain unverified. Oracle has not been provisioned.
The portable Oracle installer covers API/MCP core and control-plane state
restore, not the complete native Hermes runtime or remote desktop federation.
No private operational data, raw tokens or encryption keys belong in Git.

- [Curated shared skill stack](docs/deployment/skill-stack.md)

- [Box-parity tools, native Playwright and private desktop viewer](docs/deployment/box-parity.md)
