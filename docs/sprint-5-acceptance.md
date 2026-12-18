# Sprint 5 acceptance evidence

## Phase 0 verification baseline (2026-12-18)

Reconciled the previous Sprint 5 handoff against live GitHub, local test suites, Oracle (`oci-hermes`), and public HTTPS endpoints:

| Claim from handoff | Reconciliation | Observed evidence |
|---|---|---|
| PRs #59–#64 merged; `main` at `92b17b9` | **VERIFIED** | `gh pr list --state merged` confirms #59 (`e0757da`), #60 (`0bedf90`), #61 (`ee22eb8`), #62 (`30d8a03`), #63 (`1592ca1`), #64 (`92b17b9`); PRs #1 and #27 open. |
| Oracle running `1592ca1`; deployment `task_f519b5d4e426b935be8a1b1b` exit 0 | **VERIFIED (partial `health.py` omitted by installer)** | `list_deployments` shows `task_f519b5d4e426b935be8a1b1b` (`SUCCEEDED`) and `task_accacffe7b1c338efeefee88` (`SUCCEEDED`). `/opt/personal-ai/pai_mcp/server.py`, `integrations.py`, and synced `routes/*.py` SHA-256 match `1592ca1`. `routes/health.py` retains 2026-12-03 contents because `update-owner-controls.sh` omits it. |
| `400 passed, 5 skipped` local tests | **STALE / ENV DIFF** | `/opt/personal-ai/.venv/bin/pytest -q` on Pi: `393 passed, 6 skipped, 1 failed` (`tests/unit/test_windows_worker.py::test_screenshot_output_budget` — `ModuleNotFoundError: No module named 'PIL'` in Pi runtime venv). `coneale-admin/worker.test.mjs`: `5 passed`. `hermes_auth/test/*.test.js`: `43 passed` across 10 files (`provider.integration.test.js` skipped/failed without `koa` installed). |
| Live MCP endpoint, 51 tools, schema `f4fdca84...`, `doc_02ed54563cfd1577` | **VERIFIED** | Both `chatgpt.token` and `claude.token` pass `verify-external-brain-mcp.py` against `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp` (`51` server tools, `server_schema_version` `f4fdca84842d035e3c045ad542dcd5e7fd2686db447adfee7f92275e13c84ba0`). `doc_02ed54563cfd1577` read back intact. `save_workflow_checkpoint` had not yet stored `coneale-sprint-5-production-consolidation` (`404`). |
| Live Beeper read & VCN tunnel | **VERIFIED (read-only); SSH check incomplete** | `oci-hermes` tunnel `127.0.0.1:23374` returns Beeper `4.3.386` `status: running`; `read_integration("beeper", "get_accounts")` succeeded live in 1645 ms (4183 ms on cold call). Direct SSH to `129.225.125.59` timed out and `100.112.89.6` required Tailscale SSH auth. |
| Domain probes (`agent` 404, `coneale` 303, `ai` 403, `tasks` 200, legacy 401) | **VERIFIED** | Confirmed live via `curl`: `relay-gcp.../mcp` 401 + 15-scope metadata; `agent.bchbenjamin.in/mcp` 404 Vercel `DEPLOYMENT_NOT_FOUND`; `coneale.bchbenjamin.in/` 303; `ai.bchbenjamin.in/health` 403; `tasks.bchbenjamin.in/` 200. |
| Worker status (`pi5` online, `instabox` offline) | **VERIFIED** | `list_nodes` shows `pi5` online (`last_seen` live) and `instabox` offline since `2026-12-15T12:40:07Z`. Tailscale shows `lenovo-ideapad-flex-5i` (Windows) active, not enrolled. |
| Intermittent `-32603` & high p95 root cause | **DIAGNOSED IN PHASE 0** | Live `oci-hermes` inspection found `hermes-auth` (`SameBotRelay.advanceOutcomes`) polling `/v1/tasks/{id}/approval-status` every 5s for terminal historical tasks (~14% CPU on single-worker `uvicorn`), `PersonalAIBearerMiddleware` using `BaseHTTPMiddleware` over SSE, `get_task(wait_seconds)` occupying `_SYNC_TOOL_CONCURRENCY`, and `query_context` opening 3 separate SQLite connections per call. |

## Phase 0 live MCP concurrency probe (Pi -> Cloudflare -> Oracle, `chatgpt.token`)

| Concurrency | `client_capabilities` (ms) | `query_context` (ms) | `list_integrations` (ms) | Errors |
|---:|---|---|---|---:|
| 1 | 400 | 149 | 187 | 0 |
| 2 | 130–249 (avg 189) | 189–775 (avg 482) | 120–565 (avg 343) | 0 |
| 4 | 229–790 (avg 476) | 458–657 (avg 560) | 476–823 (avg 621) | 0 |
| 8 | 470–918 (avg 619) | 576–1178 (avg 761) | 391–1036 (avg 709) | 0 |

## Existing external connector (historical baseline)

| Operation | Single sequential retry | Concurrent burst at 3 |
|---|---:|---:|
| `client_capabilities` | 4,521 ms | JSON-RPC `-32603` |
| `query_context` | 3,485 ms | JSON-RPC `-32603` |
| `list_integrations` | 4,990 ms | JSON-RPC `-32603` |

## Controlled transport

The Streamable HTTP regression runs 128 mixed calls at concurrency levels 1, 2, 4 and 8 with synthetic authenticated clients and simulated upstreams. A separate 16-call burst checks the shared worker ceiling. The test asserts response IDs, per-request identity, expected results and a peak of eight synchronous tool workers.

## Host probes

| Route | Observation |
|---|---|
| `agent.bchbenjamin.in/mcp` | 404 `DEPLOYMENT_NOT_FOUND` served by Vercel |
| Legacy MCP (`relay-gcp.bchbenjamin.in/pi/mcp/mcp`) | 401 with expected 15-scope protected-resource challenge |
| `coneale.bchbenjamin.in/` | 303 to `/pi/auth/connections` |
| `ai.bchbenjamin.in/health` | 403 |
| `tasks.bchbenjamin.in/` | 200 |
| `bchbenjamin.in/` | 200 |

Oracle Personal AI API, MCP, OAuth (`owner-controls-v8`), maintenance executor, `coneale-cloudflared`, and `coneale-origin-proxy` were active.

## Pre-release & post-release external benchmarks (historical Sprint 5 PR #59-#63)

128 successful connector calls before and after PR #59 with zero errors; p95 remained above targets (capabilities 1846–7318 ms, context 2634–3704 ms, integrations 2315–3222 ms). Oracle journal summaries from that window showed MCP tool p95 of 9.5 ms for capabilities, 514.8 ms for context, and 293.5 ms for integration listing; authentication p95 was 103.2 ms across 570 events (max 3.44 s).

## Public showcase preview

Local Chrome exercised 360, 390, 768, 1280 and 1440 pixel widths in light and dark modes (historical PR #60/#64). Cloudflare Pages project and hostname acceptance remain pending.

## Device and academic acceptance

| Device or environment | Browser | Desktop | Live evidence |
|---|---|---|---|
| Raspberry Pi | Worker advertised availability | Worker advertised availability | Online in `list_nodes` (`100.73.46.31`); Chrome + Wayland advertised. |
| Instabox worker | Offline in sampled registry | Offline in sampled registry | Last seen `2026-12-15T12:40:07Z`. |
| Fedora KDE laptop | Enrollment pending | Enrollment pending | Temporary authorization and expiry unverified. |
| Windows 11 laptop | Enrollment pending | Enrollment pending | Active on Tailscale (`100.124.236.96`); Windows CI passed; local enrollment unverified. |
| Local Chrome fixture | Forms, files, drag/drop, windows and tabs worked in local QA | Native gestures unverified | Fixture and zoom control exercised through Playwright. |
