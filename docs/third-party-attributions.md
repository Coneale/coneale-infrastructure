# Third-Party Attributions & Reference Architecture Audit

Verified against upstream GitHub repositories on 2026-12-17.

## Open-Source Reference Repositories Studied (Phase 6)

| Project | Repository | Audited Revision | Verified License | Reuse Decision |
|---|---|---|---|---|
| LibreChat | `https://github.com/LibreChat-AI/LibreChat` | `b3701195f68d16235f869d5ad83e0fd2b5adffb7` (2026-12-15) | **MIT** (core repository; verify separate admin modules if ever added) | Architectural reference for MCP registry (`packages/api/src/mcp/ConnectionsRepository.ts`, `MCPManager.ts`) and hardened OAuth (`packages/api/src/mcp/oauth/detectOAuth.ts`, `resourceHint.ts`, `hardenedFetch.ts`, `tokens.ts`). Coneale independently implemented an equivalent lightweight Node.js module (`deployment/gcp/hermes_auth/src/mcp-oauth.js`) to keep Oracle footprint minimal. |
| LobeHub (LobeChat) | `https://github.com/lobehub/lobehub` | `6055e2f5589e0f64791a53c15c51b4bac15e1e27` (2026-12-17) | **LobeHub Community License** (Apache-2.0 with commercial derivative restrictions) | **No code copied.** Studied integration cards, provider settings hierarchy, and responsive sidebar UX patterns only. |
| Cherry Studio | `https://github.com/CherryHQ/cherry-studio` | `0ee5fb39490cc656a638ffd8f96f22c59055009d` (2026-12-17) | **AGPL-3.0** | **No code copied** (AGPL-3.0 copyleft). Studied MCP transport diagnostics, local vs remote status presentation, and provider connection health checks only. |
| Open WebUI | `https://github.com/open-webui/open-webui` | `f8e9e6cef585b4bb83029d717ac4bef47ddb2a28` (2026-12-07) | **Open WebUI License** (BSD-style with attribution/copyright restrictions) | **No code copied.** Studied administrative section organization, model/provider configuration separation, and audit/permission layout only. |

## Core Runtime Dependencies

See [upstreams/manifest.yaml](../upstreams/manifest.yaml) for pinned runtime components (`hermes-agent` Apache-2.0, `computer-use-linux` MIT, `beeper-desktop` Proprietary, `morphic` Apache-2.0).
