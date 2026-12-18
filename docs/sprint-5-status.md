# Sprint 5 production consolidation

Workflow identifier `coneale-sprint-5-production-consolidation`.

| Area | Status | Evidence or dependency |
|---|---|---|
| Git baseline | PRODUCTION VERIFIED | Baseline Git main was `e7a3753e232d45edf0e27243ab0b6a29611c2144`. PR #58 passed Python, study, Windows, OAuth and secret scanning. Installed Oracle MCP and integration modules matched that baseline byte for byte. Full component attribution is tracked separately. |
| Recovery and MCP | CI VERIFIED — NOT DEPLOYED | PR #59 merged as `e0757da223491521375fb93af68d8f9fc8afff5d`. Main CI and Secret Scanning passed. Oracle maintenance task `task_b330f9eaf165bfac7fe2e12b` requires Telegram approval. |
| Live connector | FAILED | Three simultaneous reads returned JSON-RPC `-32603`. The same three operations succeeded sequentially. A later 128-call benchmark completed without errors, with p95 above target. Exact production failure attribution remains open. |
| Public OAuth metadata | PRODUCTION VERIFIED | Legacy resource advertises 15 supported scopes, including `integrations:read` and `integrations:write`. Active connector reported 12 granted scopes, 51 server tools and 49 permitted tools. |
| Agent hostname | FAILED | Vercel reported `DEPLOYMENT_NOT_FOUND` at `/mcp`. Legacy endpoint still issues the expected OAuth challenge. |
| Shared workflow checkpoint | IMPLEMENTED — TESTING REQUIRED | This file holds the local checkpoint. The external wrapper exposes memory saves and omits the workflow checkpoint method. |

The next production milestone is verifying the terminal Oracle maintenance result after Telegram approval. ChatGPT import, fresh OAuth acceptance, Beeper delivery and artifacts, provider lifecycles, worker failover and enrollment, administration and public frontend, desktop, and Telegram continuation remain open.
