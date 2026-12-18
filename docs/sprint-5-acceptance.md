# Sprint 5 acceptance evidence

## Phase 0 & Phase 1 verification evidence (2026-12-18)

### PR #65 pre-deployment & CI verification (`6c26b86ccf13ef6ee709c6e95767a5e1c43742c7`)

- Verified `git diff --stat 1592ca1..6c26b86` and all `update-owner-controls.sh` manifest paths (`65` `api_files`, `12` `auth_files`, 0 missing, syntax checks passed).
- Verified Oracle rollback backups (`/var/backups/hermes-owner-controls.DC5OHe`) and active `coneale-maintenance-executor.service`.
- GitHub `CI Verification` (`50329188681`: `test`, `oauth-handoff`, `study-worker`, `windows-worker`) and `Secret Scanning` (`50329188860`) passed on `main` `6c26b86`.
- Note: local Pi tokens (`hermes-pai.token`, `external-brain/chatgpt.token`, `external-brain/claude.token`) lack `deploy:execute`; deployment submission awaits an authorized `deploy:execute` client + Telegram owner approval.

### Oracle production verification of `4638ae99a1b7427fbd525a7ee0303b44a83d75a1` (`task_d6082fc3c29634431899f275`, 2026-12-18)

- **Deployment task**: `task_d6082fc3c29634431899f275` (`deploy_hermes_control_plane`, `4638ae99a1b7427fbd525a7ee0303b44a83d75a1`) completed `SUCCEEDED` at `2026-12-18T18:11:26Z` with backup `/var/backups/hermes-owner-controls.vs1l31`.
- **Installed file hashes & service health on `oci-hermes`**: matched git `4638ae99` SHA-256 on `control-plane/remote_ssh.py` (`b71929ed...`), `worker_admin.py` (`a9307b05...`), `storage.py` (`fb9778cb...`), `pai_mcp/server.py` (`71585f65...`), `routes/tasks.py` (`367e6c1a...`), and `oauth_introspection.py` (`b93ddaeb...`). All 6 services (`personal-ai-api`, `personal-ai-mcp`, `hermes-auth`, `coneale-maintenance-executor`, `coneale-cloudflared`, `coneale-origin-proxy`) active; `/health` returned `200 {"status":"ok","service":"personal-ai-api","version":"0.2.0"}`; `uvicorn` CPU dropped from ~14% to `2.1%` with `0` `approval-status` terminal polls in recent journal windows.
- **External MCP & capability verification**: `verify-external-brain-mcp.py` verified 51 tools (`server_schema_version` `74c0f0a6735d8563f4521ab333ca53a098471f2e9d30f38c7a01e6bdbe5d50a6`); `submit_task` advertises `remote_ssh_admin`; `external-brain` (`chatgpt.token`, `claude.token`) no longer lists `admin_exec/package_manage` in `policy_excluded_tools` (`hermes-pai.token` with `services:manage` + `terminal:execute` is eligible directly); `POST /pi/mcp/mcp` initialize returned `HTTP/2 200` `text/event-stream`.
- **Live external MCP concurrency benchmark (`chatgpt.token` -> Cloudflare -> Oracle, 192 total calls)**:
  - `conc=1` (8 calls): `0` errors, `p50=311 ms`, `p95=315 ms`, `max=315 ms`
  - `conc=2` (8 calls): `0` errors, `p50=308 ms`, `p95=370 ms`, `max=370 ms`
  - `conc=4` (16 calls): `0` errors, `p50=495 ms`, `p95=732 ms`, `max=732 ms`
  - `conc=8` (32 calls): `0` errors, `p50=1044 ms`, `p95=1766 ms`, `max=1836 ms`
  - `conc=8` (128 calls): `0` errors, `p50=1119 ms`, `p95=1416 ms`, `max=5347 ms`
- **Pi 5 worker helper & target reconciliation**: `/usr/local/libexec/pai-worker-admin` matches old `1592ca1c` (`cf639b6a71df65c63768343576e3b257633293c728fe3bc723aff37b9d91a0e1`), NOT PR #67 `4638ae99` (`a58c93180360961b62e2c994d5477db4d82363a8febf5ad7025d7ae0f65a1ad8`); `/opt/personal-ai/control-plane/remote_ssh.py` and `/etc/personal-ai/remote-ssh-targets.json` are absent (`ssh-keygen -F 129.225.123.226` confirmed pinned in `0600` `/home/bchbenjamin/.ssh/known_hosts`; `awarespan_oci_training` is `0600`; dry-run `resolve_target` passed locally). Inspected `provision-worker-admin.py` (enforces interactive root TTY + SHA prompt and updates all `node-agent` + required `control-plane` worker files); verified 11 destructive disk variants classify `critical` and 5 read-only forms classify `routine`.
- **Priority 4 independent findings (2026-12-18T18:28Z)**: Render `My Workspace` (`tea-d5uvj3npm1nc73c6obm0`) no longer lists `srv-dbrl0c0m7kps73cib8ag` (`ai-agent`), explaining `ai-agent-qgm1.onrender.com` `404` (`x-render-routing: no-server`); Cloudflare zone `63afbd15fc268b2d5bc16c613677ae85` still holds `ai.bchbenjamin.in CNAME ai-agent-qgm1.onrender.com proxied=True` (`403` Error 1000) and `coneale.bchbenjamin.in AAAA 100:: proxied=True` (`agent.bchbenjamin.in` falls through wildcard to Vercel `404`). `deployment/oracle/update-beeper-cli-executor.sh` (`bash -n` OK) stages `integrations/beeper/cli_executor.py` (`+495` lines in `e0757da..4638ae99`). `/opt/personal-ai/.venv` lists 40 packages without `Pillow`, whereas `/usr/bin/python3` has `PIL 11.1.0` and `/home/bchbenjamin/coneale-test-venv` passes `423 passed, 6 skipped`.

### PR #66 & Privileged SSH/worker-admin regression verification (2026-12-18)

- **PR #66 merged (`afe8c1de58c0c774b85b19a435bad7d92b23cd29`)**: `CI Verification` (`50332288488`) and `Secret Scanning` (`50332288447`) passed; **not yet deployed on `oci-hermes`**.
- **Privileged SSH & worker administration (`tests/unit/test_remote_ssh_admin.py` + `test_worker_admin.py` + `test_task_submission_contract.py` + `test_mcp_tool_discovery.py` + `test_approval_policy.py` + `tests/integration/test_api_lifecycle.py`)**: reproduced `task_212e6926191afa43c5a41d38` (`wipefs -n /dev/sdb`) and `task_9407b49abc8c7da6097e3daa` (`blkid -p /dev/sdb`, `fdisk -l /dev/sdb`), verified `version: 2` Ed25519 `approval_digest` tamper/expiry/replay/rejection-evasion resistance, shell-injection blocking, pinned `known_hosts`, secret redaction, external-brain capability discovery parity, and preserved unprivileged `exec`/`shell` escalation blocks. Full suite in `/home/bchbenjamin/coneale-test-venv` (`-r requirements.txt` including `Pillow`): `423 passed, 6 skipped`; root `/opt/personal-ai/.venv`: `422 passed, 6 skipped, 1 failed` (`test_screenshot_output_budget` missing `PIL`); Cloudflare/Edge Node tests: `13 passed`; `hermes_auth` unit tests: `16 passed`. Live AWARESPAN acceptance remains **CI VERIFIED / BLOCKED — OWNER ACTION** until Oracle deploy and `/etc/personal-ai/remote-ssh-targets.json` provisioning on `pi5`.

### Priority 2–4 local verification (2026-12-18)

- **Encrypted ChatGPT history importer (`tests/unit/test_chatgpt_archive_import.py` + `test_context_budget.py` + `test_memory_and_scheduling.py`)**: `9 passed` — verified AES-256-GCM ciphertext storage, credential redaction before indexing, resumable crash recovery from `last_cursor`, duplicate import deduplication, malformed archive rejection, AwareSpan `awarespan:owner-private` owner-only isolation, reindex from encrypted archive, full deletion, and `/v1/context/imports` API RBAC.
- **Beeper artifact transfer (`tests/unit/test_beeper_artifact_transfer.py` + `test_beeper_cli_executor.py` + `test_mcp_integrations.py`)**: `25 passed` — verified 6 MiB bounds, chunked resumable upload/download, per-chunk and assembled SHA-256 checks, owner-scoped `client_id` enforcement, TTL expiry & cleanup, idempotent `send_artifact` replay, `reply_to`, and strict `beeper:write` scope gating.
- **Temporary worker enrollment & placement (`tests/unit/test_temporary_worker_enrollment.py` + `test_worker_and_browser_sessions.py` + `test_execution_placement.py`)**: `18 passed` — verified short-lived `POST /v1/nodes/temporary-enroll`, explicit `AUTOMATIC`/`BROWSER_ONLY`/`FULL_DESKTOP` modes, expiry/revocation enforcement, and foreground-only cleanup without persistent startup services.
- **External provider & domain probes**:
  - `https://ai.bchbenjamin.in/health` returned Cloudflare Error 1000 (`DNS points to prohibited IP` due to orange-cloud proxied CNAME to Cloudflare-backed `ai-agent-qgm1.onrender.com`, `srv-dbrl0c0m7kps73cib8ag`, free plan, Singapore).
  - Cloudflare token `1fd04a3d18eb2672845f10a788d9ffa8` returned `200` on `/user/tokens/verify` and zone `bchbenjamin.in`, and `403` on `/accounts/47330b9b7b40a0a10651f61cc391b84f/pages/projects`.
  - Monid (`https://mcp.monid.ai/.well-known/oauth-protected-resource/v1`) advertised Clerk OAuth (`https://clerk.app.monid.ai`) + PKCE `S256` + dynamic registration; Instabox (`https://api.instabox.sh/mcp`) returned HTTP `401 missing_key` (`ibk_...`).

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
