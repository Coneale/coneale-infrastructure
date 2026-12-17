# Coneale Platform Architecture

This document consolidates the live Coneale architecture across control plane, execution workers, cloud management, MCP integrations, and AI inference. See also root [ARCHITECTURE.md](../ARCHITECTURE.md) and [docs/decisions/](decisions/).

## 1. Architectural Boundaries

```
  Authorized AI Clients (ChatGPT, Claude, Codex, Gemini, Native Hermes)
        │  HTTPS / Streamable HTTP MCP + OAuth 2.1 Bearer
        ▼
  Cloudflare Edge (coneale.bchbenjamin.in / relay-gcp.bchbenjamin.in)
        │  Cloudflare Tunnel (coneale-oracle-ingress) -> 127.0.0.1:18087 (nginx)
        ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │ Oracle Control Plane (oci-hermes, 100.124.153.66 / 10.0.1.42)       │
  │  • hermes-auth (18083): OAuth/OIDC, sessions, admin UI, MCP registry│
  │  • personal-ai-api (8000): AuthN/Z, task lifecycle, cloud registry, │
  │    node registry, audit log, context/workflows (/var/lib/pai-api)   │
  │  • personal-ai-mcp (8765): Official MCP SDK Streamable HTTP adapter │
  │  • coneale-maintenance-executor: Telegram-gated production deploys  │
  │  • hermes-gateway-oracle + VCN tunnel (127.0.0.1:23374 -> Beeper)   │
  └──────────┬───────────────────────────────┬──────────────────────────┘
             │ Outbound HTTPS polling        │ Private VCN (10.0.1.152)
             ▼                               ▼
  ┌─────────────────────────┐     ┌─────────────────────────────────────┐
  │ Execution Workers       │     │ Oracle Beeper / Tasks (oci-beeper)  │
  │  • pi5 (ARM64, Wayland, │     │  • beeper-server (127.0.0.1:23374)  │
  │    Chrome, desktop)     │     │  • coneale-tasks (127.0.0.1:18090)  │
  │  • instabox (x86_64)    │     │  • cloudflared (tasks.bchbenjamin)  │
  │  • linux/windows/gcp    │     └─────────────────────────────────────┘
  └─────────────────────────┘
```

## 2. Subsystems

1. **Control Plane (`personal-ai-api` + `control-plane/`)**:
   - Owns client identity, scopes, independent approval gates, durable task state, worker registry, cloud provider registry, context indexing, and hash-chained audit logs.
   - Single-writer SQLite database on Oracle boot volume (`/var/lib/pai-api/control-plane.sqlite3`).
   - Never executes worker tasks locally on Oracle.
2. **Task Execution Engine (`node-agent/`)**:
   - Outbound-polling worker daemon (`pai-agent`) communicating over HTTPS to `/v1/nodes/{node_id}/*`.
   - Separates task execution from heartbeat/control loop so long-running tasks (>30s, builds, CLI installs) continue sending heartbeats, stream bounded log chunks, report progress, and respond to cancellation requests without losing node liveness.
   - Persists durable pending results under `/var/lib/pai-agent/pending-results` before reporting.
3. **Cloud Management Subsystem (`control-plane/cloud/` + `personal-ai-api/routes/cloud.py`)**:
   - Centralizes cloud provider adapters (OCI, GCP, Cloudflare, Render, Vercel, GitHub, Turso, Neon), connection lifecycle (`not_connected`, `authorization_required`, `connected`, `expired`, `insufficient_permissions`, `unavailable`, `revoked`), resource inventory, native CLI capability diagnostics, and confirmation-gated operations.
4. **Universal MCP & Integration Registry (`hermes_auth/src/mcp-registry.js`, `pai_mcp/integrations.py`)**:
   - URL-first central registration, Streamable HTTP / SSE / stdio transport discovery, OAuth 2.1 + PKCE + protected-resource/authorization-server metadata discovery, encrypted credential storage, per-client tool grants, and health checks.
5. **Browser & Graphical Computing (`integrations/browser/`, `integrations/desktop/`)**:
   - Wayland (`labwc`) native inspection (`grim`, `wlr-randr`, `wtype`, `wayland-mcp`) and consent-based browser integration with explicit session selection, visible indicators, expiry, and revocation.
6. **AI Inference Gateway (`ai.bchbenjamin.in`)**:
   - Layer 1 inference-only router (OpenAI/Anthropic-compatible APIs) isolated from personal context and control-plane credentials.
7. **Trust Domain Isolation & Legacy Optionality**:
   - Oracle (`oci-hermes`) and Raspberry Pi loopback (`127.0.0.1:8000`) maintain separate token stores; Oracle-issued `PAI_HERMES_API_KEY` tokens are intentionally rejected by Pi loopback rather than bridging trust boundaries without explicit configuration.
   - `simular_box` (`box_health_probe`) is retained solely as a `legacy-optional` compatibility adapter and is not a required Coneale infrastructure dependency.
