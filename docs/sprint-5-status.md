# Sprint 5 production consolidation

Workflow identifier `coneale-sprint-5-production-consolidation`.

| Area | Status | Evidence or dependency |
|---|---|---|
| Git baseline | PRODUCTION VERIFIED | Baseline Git main was `e7a3753e232d45edf0e27243ab0b6a29611c2144`. PR #58 passed Python, study, Windows, OAuth and secret scanning. Installed Oracle MCP and integration modules matched that baseline byte for byte. Full component attribution is tracked separately. |
| Recovery and MCP | PRODUCTION VERIFIED | PR #59 merged as `e0757da223491521375fb93af68d8f9fc8afff5d`. Main CI and Secret Scanning passed. Oracle maintenance task `task_b330f9eaf165bfac7fe2e12b` completed. Installed MCP files matched the release, and 128 post-release external calls completed successfully. Latency targets generally remain unmet. |
| Live connector | FAILED | Three simultaneous reads returned JSON-RPC `-32603`. The same three operations succeeded sequentially. A later 128-call benchmark completed without errors, with p95 above target. Exact production failure attribution remains open. |
| Public OAuth metadata | PRODUCTION VERIFIED | Legacy resource advertises 15 supported scopes, including `integrations:read` and `integrations:write`. Active connector reported 12 granted scopes, 51 server tools and 49 permitted tools. |
| Standalone showcase | CI VERIFIED — NOT DEPLOYED | PR #60 merged. Local Chrome acceptance and motion evidence are available. Cloudflare Pages and Custom Domain inventory returned HTTP 403. |
| Agent hostname | FAILED | Vercel reported `DEPLOYMENT_NOT_FOUND` at `/mcp`. Legacy endpoint still issues the expected OAuth challenge. |
| Shared workflow checkpoint | IMPLEMENTED — TESTING REQUIRED | Local checkpoint maintained here. Owner-shared memory saved through the external connector as `doc_9b9b957e06c642c4`. The external wrapper omits the workflow checkpoint method. |
| Oracle placement and fixture | DEPLOYED — ACCEPTANCE PENDING | PR #61's Oracle changes are installed in the consolidated release. Simulated Pi-offline routing and local fixture acceptance passed. Worker upgrade and real-device tests remain open. |
| Connector diagnostics | PRODUCTION VERIFIED | Reviewed release `1592ca1c2a85e76efae3a55b48824fb072ec6ccc` installed. The external connector returned the new schema fingerprint. Fresh-client onboarding still needs account-specific acceptance. |
| ChatGPT export preflight | CI VERIFIED — NOT DEPLOYED | PR #62 merged. Worker-side dry-run checks synthetic archives. Durable encrypted import, reindex and account-to-account acceptance remain open. |
| Beeper executor and scoped reads | PRODUCTION VERIFIED | Reviewed executor bytes matched the installed version. Post-install account and chat lists succeeded. Search returned a declared partial timeout. Write, artifact delivery and restart acceptance remain open. |
| Monid / Instabox MCP | BLOCKED — OWNER ACTION | Monid discovery identified Clerk, S256 and registration support. Instabox responded to an unauthenticated initialize request with 401. Owner authorization is still required. |
| AI gateway | BLOCKED — EXTERNAL PROVIDER | The configured Render origin recovered from an initial timeout and returned HTTP 200 using its service hostname. The public gateway and direct origin request with the custom Host header both returned 403. No gateway DNS, data or deployment changes were made. |

The reviewed Oracle rollout and external manifest diagnostics are verified. The next production work requires Cloudflare deployment access, separate client OAuth authorization, and authorized device sessions. Fresh-client OAuth, cross-client memory recovery, Beeper writes and artifact transfer, provider lifecycles, temporary enrollment, real browser and desktop gestures, and native Telegram continuation remain open.
