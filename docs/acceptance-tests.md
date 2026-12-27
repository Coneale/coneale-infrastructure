# Coneale Acceptance Tests

## Verification Results (2026-12-17, Sprint 2 branch `fix/coneale-sprint2-stabilization`)

- Python compile check (`python -m compileall -q control-plane personal-ai-api node-agent pai_mcp integrations`): **PASSED**
- Shell syntax check (`bash -n deployment/oracle/update-owner-controls.sh`): **PASSED**
- Core Python test suite (`pytest -q tests --ignore=tests/unit/test_windows_worker.py`): **354 passed, 4 skipped**
- Windows worker suite (`pytest -q tests/unit/test_windows_worker.py` with system PIL): **12 passed, 1 skipped**
- Study worker acceptance (`tests/study_worker_acceptance.py` in `coneale-study` venv): **7 passed**
- `hermes_auth` JS test suite (`npm test` in `deployment/gcp/hermes_auth`): **54 passed, 0 failed**
- Cloudflare admin worker suite (`node --test deployment/cloudflare/coneale-admin/worker.test.mjs`): **5 passed, 0 failed**
- Live `pai-agent` execution-helper probe (`sudo -n /usr/local/libexec/pai-privileged user-exec -- ...`): **PASSED** (detects `/run/user/1000/wayland-0`, `gh`, `wrangler`, `render`, `cloudflared`, `google-chrome` without weakening `ProtectHome`)
- Live Monid Clerk OAuth discovery (`discoverOAuthMetadata('https://mcp.monid.ai/v1')`): **PASSED** (`authorization_server=https://clerk.app.monid.ai`)
- Live Pi Wayland desktop screenshot (`coneale-desktop screenshot '{}'`) & local browser fetch (`coneale-browser fetch`): **PASSED**
- Live Oracle MCP `tools/list` via `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp`: **HTTP 200, 49 tools** (Sprint 2 adds `list_deployments` -> **50 tools**)
- Pi disk hygiene cleanup (`go-build`, `uv`, `npm _cacache`): **PASSED** (freed 5.5 GiB: `6.5G -> 12G` free, `89% -> 79%` used)

## Previous Sprint Results (2026-12-17, branch `fix/coneale-master-repair`)

- Python compile check (`python -m compileall -q control-plane personal-ai-api node-agent pai_mcp integrations`): **PASSED**
- Shell syntax check (`find . -name "*.sh" ... -exec bash -n {} +`): **PASSED**
- Python test suite (`pytest -q`, with system Pillow for `test_windows_worker.py`): **359 passed, 5 skipped** (347 core + 12 Windows worker; 5 skipped for Windows/live-env-only checks)
- Study worker acceptance (`tests/study_worker_acceptance.py` in `coneale-study` venv): **7 passed**
- `hermes_auth` JS test suite (`npm test` in `deployment/gcp/hermes_auth`): **54 passed, 0 failed**
- Cloudflare admin worker suite (`node --test deployment/cloudflare/coneale-admin/worker.test.mjs`): **5 passed, 0 failed**
- Native MCP browser regression (`node test/native-mcp-browser.mjs` with `/usr/bin/google-chrome`): **PASSED** (`390px` & `1280px`)
- Redesigned console Playwright visual/responsive/theme check (`/usr/bin/google-chrome` over local HTTP with strict CSP): **PASSED** (`1440x900` 220px sidebar + 984px main, `768x1024` single-col, `390x844` single-col, zero horizontal overflow, `activeNav` active-state verified, light↔dark theme toggle verified)
- Controlled >30s execution workload (`TaskRunner` running `sleep 32`): **PASSED** (`duration=32.02s`, `returncode=0`, `stdout='start\ndone_32s\n'`)
- Live Wayland screenshot on `pi5` (`coneale-desktop screenshot '{}'`): **PASSED** (`1440x900`, `b64_len=20312`)
- Live cloud capability & sync probes on `pi5`:
  - `wrangler 4.171.0` & `cloudflared 2026.11.2` exposed on `~/.local/bin` PATH.
  - `CloudflareAdapter().sync()`: `insufficient_permissions` (`dns:read`, `tunnels:read`, `zones:read` operational with 40 live resources; `pages:read` missing on token).
  - `GitHubAdapter().sync()`: `connected` (`bchbenjamin`, 30 repositories).
  - `RenderAdapter().sync()`: `authorization_required` (`render login` / `RENDER_API_KEY` needed).
