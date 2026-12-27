# Deployment inventory and known limits

Repository: https://github.com/Coneale/coneale-infrastructure
Updated 2026-12-09. Older dated notes below are historical
checkpoints. The live verification section below is the current source of
truth.

## Messaging verification — 2026-12-09

- The Oracle Beeper loopback tunnel at `127.0.0.1:23374` returns HTTP 200 for
  its health endpoint, and the Beeper OAuth metadata advertises that same
  issuer and the `read`/`write` scopes. The Oracle Hermes profile has its own
  `beeper_oracle` DCR registration, but no token was issued and the connection
  remains disabled pending authorization.
- Browser PKCE requests included S256, state, resource and the exact registered
  `http://127.0.0.1:27890/callback` URI. The callback listener and SSH forward
  were reachable, but the Beeper headless authorization page displayed
  “Continue in the app” and never redirected to the callback. This is a client
  approval limitation, not evidence that the existing Beeper account is logged
  out. The existing account/profile was not reset or re-enrolled.
- The Pi's local `beeper-profile-hermes-test` process is a separate test
  profile, not the authoritative messaging source. Oracle messaging must flow
  through the central MCP and its separately authorized upstream grant.

## Live verification — 2026-12-05

- Oracle `hermes-network-vnic` is reachable from the Pi over Tailscale. The
  Personal AI API, MCP, OAuth service, and Telegram relay are active. OAuth
  reports `owner-controls-v7`; the public MCP returns HTTP 401 when called
  without authorization. The root-owned maintenance executor is enabled and
  running after a protected state directory was provisioned.
- The v7 Telegram approval path was exercised: a private owner callback was
  accepted once, the original message advanced, and duplicate callback replay
  was rejected. An exact approved maintenance request then failed safely
  before any deployment file changes because its submitted SHA was mistyped;
  that same Telegram message now displays failure. A corrected request for
  main commit `1cb4804e853f5e7dc19750bf565f284463b1f796` is pending its one
  owner Telegram approval. No authenticator or browser approval step is used.
- The MCP server running from `/opt/personal-ai` registers 24 tools, including
  desktop, screenshot, browser, file and skill tools. The connected
  ChatGPT/Codex wrapper still exposes 13 cached methods. Through the existing
  external MCP wrapper, a Pi screenshot was returned as image content, a test
  calculator was launched and discovered in the Labwc window list, a mouse
  click and a keyboard digit were dispatched, and screenshots verified the
  calculator value changed. The test calculator was closed. The authenticated
  Cloudflare browser session and Cloudflare dashboard were not verified.
- The existing `pi5` worker is online and completed the MCP desktop tasks.
  Oracle reports approximately 945 MiB usable RAM, 357 MiB available, 614 MiB
  swap used, and 14 GiB disk free (sampled immediately after the v7 rollout).
- Oracle's Beeper integration still reports unconfigured. Controller-to-Beeper
  private TCP connectivity exists, but the controller SSH key is not
  authorized on Beeper. Nodaroo also rejects the controller key. Beeper
  Tailscale has not been removed, and no Beeper or Nodaroo production service
  changes were made.
- The two control-plane databases remain divergent; neither was merged. The
  existing verification backups and session data remain untouched. Coneale
  Tasks is not deployed. No DNS or Cloudflare Pages changes were made; the
  connected browser did not provide a verified Cloudflare dashboard session.

### Current owner action

Press **Approve** on the single Telegram message for task
`task_bec415dd38567e92bb1738c3` to install the exact reviewed maintenance
executor fix. It will update API/MCP/OAuth source from the stated main commit,
preserve credentials and databases, run health checks, and roll back on
failure. This task expires 15 minutes after creation; no SHA re-entry or
authenticator code is required.

## Live verification — 2026-12-04

- Oracle `hermes-network-vnic` is reachable directly from the Pi over Tailscale
  at `100.124.153.66`, using strict host-key checking against the already
  verified `10.0.1.42` host key. API, MCP and `hermes-auth.service` are active
  with zero restarts. The `opc` account has noninteractive sudo. Oracle has
  about 945 MiB RAM, 293 MiB available, 749 MiB swap used, and 14 GiB free on
  `/`.
- The Oracle user unit `hermes-gateway-oracle.service` is enabled and active.
  Its installed description says Telegram is held for cutover; this check did
  not verify Telegram polling or a message round trip. Do not start another
  poller until the source consumer and state are reconciled.
- Public unauthenticated MCP returned HTTP 401 with the expected
  `resource_metadata` challenge. The existing ChatGPT OAuth identity reported
  its scopes, saw `pi5` online, and submitted `free -h` to `pi5`; task
  `task_a5690d0f966c1d9b13a6b166` completed with exit code 0 in under three
  seconds. The ChatGPT connector's current tool wrapper exposes 13 tools; the
  expanded MCP source capabilities are not installed on Oracle yet.
- The Pi's existing API, MCP and two node-agent services are all active with
  zero restarts. One `personal-ai-node.service` targets the Pi-local API at
  `127.0.0.1:8000`; `personal-ai-node-oracle-staging.service` targets Oracle
  and uses the same `pi5` node identity. This is a duplicate-poller risk, not
  one canonical node setup. Do not disable either service until task queues
  and database differences are reconciled and the intended Oracle-facing
  worker is made canonical. The Pi native Hermes gateway was not found active;
  the AWARESPAN Telegram bot is separate and remains active.
- The Pi has about 453 MiB RAM available and its 2 GiB zram swap is full. The
  Pi's API/MCP and duplicate node services remain running pending safe
  reconciliation. AWARESPAN, Tailscale, KDE Connect and the graphical desktop
  were left untouched.
- Both control-plane SQLite databases pass `PRAGMA quick_check`, but are
  divergent. Oracle counts: 1,219 audit events, 14 clients, 26 context
  documents, 1 node, 596 tasks and 14 token records. Pi counts: 1,327 audit
  events, 5 clients, 22 context documents, 1 node, 654 tasks and 5 token
  records. Do not overwrite one database with the other. Online SQLite backup
  copies were created with mode 0600 at
  `/var/backups/coneale/control-plane-oracle-20261204T171717Z.sqlite3` and
  `/var/backups/coneale/control-plane-pi-20261204T171717Z.sqlite3`; both
  copies passed `quick_check`.
- Native Hermes `state.db` on both hosts also passes `PRAGMA quick_check`.
  Oracle currently has 41 sessions/606 messages and Pi has 37 sessions/569
  messages. Message contents were not read, and equality/complete history
  migration has not been proven. Keep both histories intact until an
  application-supported reconciliation is reviewed.
- Oracle cannot yet SSH to Beeper `10.0.1.212`: the private port responds, but
  the controller key is rejected with `Permission denied (publickey,...)`.
  The Beeper MCP integration reports unconfigured. Nodaroo likewise rejects
  the controller's noninteractive SSH identity. The private key is not
  transferred; the corresponding public keys still need owner-side
  authorization on those hosts.
- The configured Box integration health probe failed with a runtime error;
  the separate Simular Box shell reports its wallet is empty. No independent
  Box execution was claimed.
- GitHub repositories are now `coneale-infrastructure`, `coneale-web`, and
  `coneale-tasks`. Infrastructure PR #18 merged as `ef9094d`; PR #17's MCP
  screenshot/branding implementation remains the installed-source baseline,
  not a verified Oracle deployment. The web repo has an open Coneale rebrand
  PR; Vercel's only status is a failed `Account is blocked` deployment check.
  The existing Vercel project was renamed `coneale-web` without changing its
  SSO protection or Hermes compatibility domain. Attaching
  `coneale.bchbenjamin.in` was rejected with team fair-use HTTP 402; the
  hostname resolves to Vercel but returns 404. `tasks.coneale.bchbenjamin.in`
  does not complete TLS. No DNS record was changed.

### Current production gates

- A fresh authenticated MCP check at 2026-12-04 17:30 UTC reports `pi5` online
  and execution-ready. The existing owner MCP client has twelve scopes and
  lacks `tasks:approve` and `nodes:admin`. Its current tool wrapper still has
  thirteen tools; desktop screenshot/input tools from newer source are not
  deployed or exposed to this client.
- Owner maintenance request `task_90aa2117e1bd694681e02bcb` is approved but
  remains a legacy `owner_action_required` task, with no execution result. It targets the
  previously reviewed release `75272f4cfcfa5db08f5ae6c7d668bd1a47f11c26`.
  Approval authorizes the owner-local deployment procedure; it does not mean
  that deployment occurred. The local administrator installer requires an
  interactive owner session, exact SHA confirmation, and verified private
  Telegram chat ID. No service was changed from this task runner.
- Cloudflare browser inspection is not performed until the connected MCP
  exposes the authorized desktop/browser tool or another approved interactive
  browser integration is available. Do not use shell automation against the
  owner's authenticated tabs.
- No Pi or Oracle service was restarted or disabled, no Beeper session was
  changed, and no production database was merged. The backups above provide a
  recovery point before controlled reconciliation.

## Latest repository verification — 2026-12-04

- Infrastructure PR #19 was merged into `main` as
  `9e430bdae806b70407b551e9502650165f48e5f5`. It records the live Oracle
  topology and deployment gates.
- Its first CI run resolved FastAPI 0.165.1 and Starlette 1.10.0, whose new
  telemetry logger integration raised a `TypeError` on FastAPI requests and
  caused dependent MCP auth checks to return 401. `requirements.txt` now caps
  FastAPI below 0.120 pending upstream compatibility. The complete CI suite,
  OAuth handoff tests, secret scan, and Windows worker tests passed before
  merge. No production service was upgraded as part of this dependency fix.
- The unauthenticated public MCP check still returns HTTP 401 with the expected
  OAuth resource metadata challenge. The Coneale web host returns HTTP 404;
  the tasks host does not complete TLS. The Vercel account/domain quota block
  remains unresolved and no DNS records were changed.

## Current Pi

- Raspberry Pi 5 4 GB, aarch64; permanent 64 GB microSD boot.
- 256 GB OSC SSD, ext4, UUID cbdf283b-2951-44de-945e-c082bf87f337,
  optional at /mnt/pi_data; target control-plane DB /var/lib/pai-api/control-plane.sqlite3 on microSD.
- Owner bchbenjamin; system services personal-ai-api, personal-ai-mcp,
  personal-ai-node and tailscaled; user Hermes gateway
  hermes-gateway-e86e8d0b and ingress/origin services. Verify enablement
  and lingering on actual machine; systemd active alone is not enough.
- Canonical runtime ~/.hermes-pi, application ~/.hermes, installed control
  plane /opt/personal-ai and protected configs /etc/personal-ai.
- Historical Pi checks covered authenticated thirteen-tool discovery, ordinary
  terminal execution and a separate Pi test-profile account lookup; the latter
  does not validate production Oracle Beeper access. Reboot acceptance is still
  outstanding.
- Oracle Beeper is reached only through the controller's private loopback
  tunnel on port 23374; no Pi-local Beeper endpoint is an agent route. Hermes
  native API 8642, Personal AI API
  8000, MCP 8765, Caddy origin 18080. Existing Pi relay uses
  https://relay-gcp.bchbenjamin.in/pi/mcp/mcp via Cloudflare Tunnel, GCP Nginx
  and persistent private Tailscale Serve HTTPS. Reverse SSH is retired per
  the deployment report; no Funnel.
- GCP private Gateway staging uses the fast-profile release 0253aba. Native
  Hermes fast-profile inference and tool continuation passed; canonical
  config contains ai-gateway-fast and context limits, but the existing
  Telegram service has not yet been restarted to verify activation.
- Pi/Box execution roles, Redmi/Instabox inference roles. Box is not
  connected to Pi Tailscale as last observed; no Tailscale Funnel configured.

## External clients

- ChatGPT remote MCP uses centralized OAuth. Authenticated execution is
  independently verified; the former portable desktop plugin is historical.
- Claude web sign-in was required in Box. Claude Code local config and
  headers helper are in deployment/clients. Dedicated tokens under
  ~/.config/personal-ai/external-brain; no raw credentials in Git.
- Gemini Developer Mode was observed with custom HTTPS MCP and OAuth client
  ID/secret inputs. No fixed header input; OAuth integration pending.
- Morphic frontend https://hermes.bchbenjamin.in uses native Hermes relay.
  Preserve the original UI and owner authentication. Do not store its
  deployment secrets in this repository.

## Capability baseline

13 tools: list_nodes, get_node_status, submit_task, get_task, query_context,
client_capabilities, read_context_document, remember_context,
list_integrations, read_integration, box_health_probe,
list_native_conversations, read_native_conversation.
External-brain tokens cannot have nodes:admin or tasks:approve. Box health
probes, read-only Beeper, read-only history, approved context records only.
No automatic full chat export, native memory sync, arbitrary Box execution,
external desktop control or Beeper mutation. Current client tools are
independent of Gateway inference. Device transport is the private GCP relay.

## Reboot verification

Run nodes/pi5/verify.sh, check enabled units and user linger, then run
deployment/install/verify-external-brain-mcp.py with the owner-local token.
Verify actual authenticated hostname, memory retrieval, Beeper and Box
separately. Check public relay with authorized client; 401 alone is not
a proof of successful tool calls. Never print credentials or conversations
in diagnostics. A crash-interrupted task may require reconciliation.

The current storage design places essential state on the permanent microSD at
`/var/lib/pai-api/control-plane.sqlite3`, `/var/lib/pai-agent`, and the
canonical Hermes runtime in the owner's home. The removable SSD is optional.
The 2026-11-28 inspection found it absent after repeated USB disconnects. The
original production database could not be recovered from the microSD during
that inspection; no replacement database should be initialized until the
original SSD or a verified backup is available.

## Additional Linux nodes and Pi resource budget

See [Linux worker enrollment](linux-worker.md) and [Pi resource policy](pi-resource-policy.md). The laptop worker is implemented but not enrolled. The Pi remains the always-on coordinator and AWARESPAN edge inference device.

## Beeper headless migration

Beeper Server 4.3.366 is active/enabled in the owner user manager; verified account and first sync complete. Desktop stopped and archived; native Hermes config uses tested local stdio MCP. Existing external adapter and cached Telegram session migration remain pending. See [integration runbook](../../integrations/beeper/README.md).
