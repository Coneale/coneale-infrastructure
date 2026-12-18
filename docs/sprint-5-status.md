# Sprint 5 production consolidation

Workflow identifier `coneale-sprint-5-production-consolidation`.

| Area | Status | Evidence or dependency |
|---|---|---|
| Git baseline | CI VERIFIED — NOT DEPLOYED | GitHub main was `e7a3753e232d45edf0e27243ab0b6a29611c2144`. PR #58 passed Python, study, Windows, OAuth and secret scanning. Installed Oracle MCP and integration modules matched that baseline byte for byte. Full component attribution is tracked separately. |
| Recovery and MCP | IMPLEMENTED — TESTING REQUIRED | Local Sprint 5 branch recovers test coverage and isolates synchronous SDK tool calls from the transport loop. |
| Live connector | FAILED | Three simultaneous reads returned JSON-RPC `-32603`. The same three operations succeeded sequentially. Exact production failure attribution remains open. |
| Public OAuth metadata | PRODUCTION VERIFIED | Legacy resource advertises 15 supported scopes, including `integrations:read` and `integrations:write`. Active connector reported 12 granted scopes, 51 server tools and 49 permitted tools. |
| Agent hostname | FAILED | Vercel reported `DEPLOYMENT_NOT_FOUND` at `/mcp`. Legacy endpoint still issues the expected OAuth challenge. |
| Shared workflow checkpoint | FAILED | External checkpoint save returned `-32603`. This file holds the local checkpoint. |

The next milestone is full CI on the recovery/MCP changes, then reviewed deployment through Telegram owner approval. ChatGPT import, fresh OAuth acceptance, Beeper delivery and artifacts, provider lifecycles, worker failover and enrollment, administration and public frontend, desktop, and Telegram continuation remain open.
