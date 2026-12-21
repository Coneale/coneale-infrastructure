# Oracle-managed Lightning CPU node

Updated 22 December 2026 (Asia/Kolkata). Source implementation is **not production-ready** until
provider authorization, account free admission and all live execution/stop tests pass.
No paid credits, GPU, additional storage or repeated free entitlement are authorized.

## Identity and placement

Node `lightning-01` / Studio `scratch-studio-devbox` / teamspace `default-project`.
Oracle is the lifecycle/SSH hub; Pi5 is only a development worker, never a network hop.
The provider socket runs as the existing Oracle `opc` identity. It uses the existing
SSH identity and pinned known-hosts file, without copying private keys into API, MCP,
Studio or browser. `pai-api` communicates through a mode0660 Unix socket; Linux peer
credentials are checked. No new externally accessible server or shared credential.

The existing outbound node-agent executes ordinary approved work, streams logs,
returns results and implements cancellation/timeouts. The adapter only wakes/stops
and probes its provider; it is not a second shell execution engine. One-time worker
enrollment must use the reviewed existing installer with
`CONEALE_NODE_TRANSPORT=ssh_public` and the verified HTTPS Oracle API URL. Default
Pi enrollment still requires Tailscale. A scoped node credential is sent securely via
SSH/stdin or the existing enrollment interface, never chat or command arguments.
The worker's user systemd service must be verified on the actual Studio before enabling
wake. A non-systemd Studio needs an officially supported persistent startup mechanism;
that path has not been verified or silently invented.

## Verified observations (actual Oracle)

- Native official CLI `lightning2026.12.16` is already installed at opc's local bin.
  SHA-256 `575232e5496ec008c03fb5b4be280801b51add3df0156ea700c8579b8dedd1e6`
  matches the binary extracted from Lightning-AI/sdk v2026.12.16's published archive,
  whose published SHA-256 was checked. No replacement or redundant installation.
- `lightning auth status -o json` exits9/UNAUTHENTICATED.
- `lightning studio get scratch-studio-devbox --teamspace default-project -o json`
  exits10/TEMPORARILY_UNAVAILABLE and refers to https://platform.lightning.ai/recovery.
  This is distinct from authentication and is never bypassed through another API.
- Oracle's strict-key SSH command reports Studio not running, then publickey denial.
  Sleeping classification now takes precedence over the appended generic denial.
- Owner-reported4vCPU/15GiB RAM and filesystem capacity remain historical observations;
  effective cgroup limits, GPU and persistent storage allowance are not live verified.

Current supported native CLI syntax was read from installed help and official docs:

```
lightning auth status -o json
lightning teamspace list -o json
lightning studio get scratch-studio-devbox --teamspace default-project -o json
LIGHTNING_TEAMSPACE=default-project lightning studio start scratch-studio-devbox --machine cpu-4 -o json
LIGHTNING_TEAMSPACE=default-project lightning studio stop scratch-studio-devbox -o json
```

Do not use the obsolete --name form. Never use --create, GPU, machine switching or
--no-max-runtime in automatic execution. The actual start adapter is deliberately
blocked until the account-admission evidence contract is verified. Public price lists
or a15-credit balance do not prove account eligibility. Start syntax is documented,
not evidence that it ran successfully.

## Billing and lifecycle implementation

Disabled policy is installed by default; no Studio is started during deployment.
State and event history live in the existing Oracle SQLite database, in additive
managed-node tables; no separate lifecycle database or resident worker is introduced.
The existing Oracle scheduler runs lifecycle ticks. The provider bridge is socket
activated and exits when idle. Fixed operations only; no arbitrary CLI flags/commands.

A tracked start persists a conservative request-time session deadline BEFORE issuing
provider start. Never use Studio created_at as session start. Unknown manually started
session age causes refusal of new work and a provider-stop attempt. Defaults:

| Phase | Deadline |
|---|---|
| Drain, refuse new work |3h30m|
| Record checkpoint/task references and request artifact finalization |3h40m|
| Mandatory provider stop, cancel active task through existing mechanism |3h45m|
| Maximum provider free window |4h; never a4.9h threshold|
| Idle stop |10minutes|

Retries are bounded3 with backoff and provider confirmation; unknown outcomes are
never reported as stopped. Failure sets owner_attention_required and sends a warning
through the existing owner Telegram relay. No new Telegram poller. Ambiguous sends
are persisted/deduplicated and do not establish delivery. Stop failure remains visible
in lifecycle history and the dashboard. Controller restart preserves original deadlines;
clock rollback triggers conservative stop. Ambiguous starts are not blindly repeated.
Worker claims are independently gated by the tracked session deadline, conservative
full task timeout and drain state. No silent device fallback or non-idempotent replay.
Automatic placement initially excludes the external provider; use an explicit target,
so sensitive work is not silently moved to Lightning.

**Limits:** checkpoint task references are durable, but workload-specific checkpoint
writing and artifact synchronization are not claimed successful merely because a phase
was reached (`artifact_sync_verified=false`). Actual Studio file persistence, transfers,
job resumption and cgroup telemetry require live acceptance. The generic node agent now
reports cgroup-v2 CPU/memory ceilings and bounds reported memory accordingly. Never
interpret df capacity as the account's free persistent allowance. No GPU is advertised.

## Provider admission blocker

The native CLI get schema advertises Studio creation time, not the active instance's
start time, and no verified account-level free-start admission field. The current
bridge returns unknown free eligibility and refuses start. A tested adapter must map
actual authenticated, authoritative provider account/session evidence before this
can be enabled: exact Studio ID, CPU4, free admission, repeated-session entitlement,
fresh verification and expiry. Synthetic tests exercise that contract; they do not
prove Lightning currently exposes those fields. Never accept a client-supplied
eligible=true flag, manually fabricated provider response or an undocumented guessed
field. Do not restart to evade provider limits.

## API, MCP and dashboard

Existing list_nodes/get_node_status include managed_lifecycle. Read-only
GET /v1/nodes/lightning-01/lifecycle requires nodes:read. Existing submit_task accepts
node_lifecycle with exactly action=start or action=stop, services:manage and independent
owner approval. It accepts no machine/GPU/credit/SSH override. Ordinary execution keeps
its existing scopes, task IDs, approval, timeout/cancellation and result retrieval.
Cached external clients need a supported tool-schema refresh for the new operation;
server registration is not external acceptance. Existing list_nodes remains compatible.

The Nodes page shows provider state, session time, billing, SSH health, idle policy,
event history and warnings. Start is visibly unavailable until account admission is
verified. Stop submits an approval-bound task and cannot claim execution from submission.
Automatic-wake/policy settings remain operator-managed while the admission contract is
blocked; no fake working toggles are displayed.

## Deployment, rollback and required owner action

The existing exact-release Telegram-approved control-plane updater includes the module,
socket/service, default disabled policy and UI. Its existing backup covers SQLite and
all changed files; rollback restores previous files and prior socket activation state.
The installer preserves existing policy, credentials, sessions, tasks and every other
worker. Enabling the socket does not start a Studio. It does not install a toolchain
or new heavy runtime on Oracle. Request approval only after CI passes, then inspect
actual deployment result and external discovery; do not stop at task submission.

Owner-only authentication, on Oracle:

```
ssh -t oci-hermes '/home/opc/.local/bin/lightning login --no-browser --no-keychain'
```

Complete the official browser flow and paste its returned code ONLY in that terminal,
not chat. No new generic infrastructure authorization is required. Provider recovery
and the authenticated free-admission check remain separate blockers even after login.
Keep enabled=false and auto_wake=false until those gates pass. Afterwards complete:
stopped discovery; free admission; approved cold task; SSH/agent readiness; Python;
artifact SHA-256; concurrent startup; timeout/cancellation; shortened idle-stop;
confirmed provider stop; persistence across a second permitted free start; simulated
deadline/drain/unknown billing/controller recovery; UI; external MCP; other nodes.
Restore3h30/3h40/3h45 timing and leave the Studio stopped.

Official references:
- https://lightning.ai/docs/platform/developers/reference/cli
- https://lightning.ai/docs/platform/developers/reference/cli/login
- https://lightning.ai/docs/platform/developers/reference/cli/studio
- https://lightning.ai/docs/platform/build/ai-studio/start-and-stop-studio
- https://lightning.ai/pricing (free Studio with4-hour restarts; account eligibility still required)

## Local verification ledger

-448 Python tests passed;6 skipped (existing environment-dependent checks).
-72 auth/UI tests passed, including persistent provider-alert deduplication.
-18 edge tests passed; shell syntax and targeted Python Ruff/compile checks passed.
-Source dashboard fixtures inspected at390/768/1280px, light/dark. These are not
 authenticated production browser acceptance.
-Reviewed source hash manifest for the pre-existing motion skill was refreshed after
 commit10a7487 changed its instructions without updating UPSTREAM.json; content and
 authorship were preserved, and the registry's pinned-file checks now pass.
-Actual Oracle SSH sleeping response, CLI version/hash, unauthenticated auth status
 and provider TEMPORARILY_UNAVAILABLE response were checked. No paid/CPU start,
 Studio file change, storage allocation or provider-account mutation occurred.
-The complete live start→execute→artifact→stop acceptance remains blocked; no such
 test is counted among the local fixture tests.
-Do not deploy the current coneale-admin Worker wholesale for this task: it also
 contains the separately gated Gateway hostname migration. After backend approval,
 patch only the existing deployed Worker's nodes POST allowlist (with a captured
 rollback version), retaining current domains/routes/assets until Gateway cutover.

## Production checkpoint (guarded installation)

Release1f98282229bfd38c758d24c6fe9a46c321f90da1 passed CI50867882932 and secret
scan50867882844. Tasktask_ceb0e08437587e10e4cf79e4 was independently approved through
Telegram message346 and completed2026-12-21T18:24:23Z, returncode0. Installer reports
backup and API verification; native profile remains owner_install_required, not verified.
API/MCP/auth/maintenance and the new provider socket are active; socket is enabled.
The installed policy has enabled=false, auto_wake=false and3h45 stop timing.

Authenticated external MCP list_nodes returned lightning-01, cpu-4, UNKNOWN,
free_only, remaining time null, auto_wake=false, unverified cgroups/GPU/storage.
Actual opc socket calls: auth_status -> provider_login_required; status ->
provider_temporarily_unavailable; ssh_ready -> studio_stopped; eligibility -> unknown;
start -> refused, account_free_admission_contract_unverified. No Studio startup.
A root socket peer was denied; existing opc and API identities use the narrow interface.

External Pi regression tasktask_5c3e85b371a635a12ea22b56 completed with exit0 and
hostname raspberrypi. Lightning execution was refused, but a live test exposed the
old MCP409 handler masking the billing/disabled reason as generic node unavailable.
A follow-up source fix returns only allowlisted, static lifecycle errors; never raw
upstream text. It requires the next exact-release approval to install.
Cloudflare Worker/domain changes have not been deployed; dashboard stop POST and
actual authenticated browser acceptance remain gated. Do not claim completed live
execution, persistence, artifact transfer, free admission or automatic shutdown.


## Verified deployment and handoff — 22 December 2026

The corrected control-plane release is **74b41233f639924492a58d8f4a1204fcfe540ce3**.
CI verification 50869136320 and secret scan 50869136256 passed. Independently
approved deployment `task_daf14233bbb9e1b4840ebc15` completed at
2026-12-21T18:31:03Z with exit code 0. Installed provider module and MCP server
SHA-256 hashes match this checkout. API, MCP, auth, maintenance executor and
provider socket were active after deployment. Native profile installation remains
`owner_install_required`; this deployment does not establish native acceptance.

An actual external MCP Python execution request for `lightning-01` was rejected:

```
lightning_management_disabled: Lightning management is disabled until provider
authorization and free billing eligibility are verified.
```

This verifies fail-closed external admission and the corrected error path. It does
**not** verify Lightning execution. The earlier malformed request using `command`
instead of `argv` was correctly rejected as invalid input, not counted as execution.

The existing `coneale-admin` Worker received only the nodes POST allowlist change
using Cloudflare's content-only update endpoint; current source containing the
separately gated Gateway hostname migration was not deployed wholesale.

- Deployment: `039ba445-bf16-46ad-816e-405eb4ec4711` at 18:30:13Z.
- Active version: `babad7a5-1db0-4de7-b8e3-75807b57f08b`.
- Rollback version: `f973b024-5c06-49e8-8088-292728dfc924` (deploy at 100%).
- Existing domains, upstream, bindings and static assets preserved; no DNS changes.
- Retrieved deployed code confirms POST route present and original origins retained.
- Production unauthenticated nodes POST returns 403; no owner session was fabricated.
- Landing content checksum before/after is identical after stripping per-request
  Cloudflare challenge injection: `0dda4994b0b63de786def2d7b8c7a9171975950381bcf609831b0280c66baa58`.
- Local deployed-module fixture verifies forwarding and cross-origin refusal.

Resource snapshot after deployment: Oracle 945 MiB RAM, 315 MiB available,
689 MiB swap used. Provider bridge was idle with no resident service process;
its independent socket remains active and service MemoryMax is 64 MiB. This is
an observation, not a measured before/after performance claim.

### Remaining dependency order

1. Owner authenticates on **Oracle as opc**, not Pi or chat:
   `ssh -t oci-hermes '/home/opc/.local/bin/lightning login --no-browser --no-keychain'`.
   Complete the official browser flow and enter its return code only in that terminal.
2. Recheck auth and official Studio metadata. Last checks remain auth exit 9
   UNAUTHENTICATED and metadata exit 10 TEMPORARILY_UNAVAILABLE. Provider recovery
   is a separate dependency; do not bypass it through undocumented endpoints.
3. Map and test authoritative account-specific free admission and session evidence.
   Current native adapter intentionally cannot start; public pricing and available
   credits are insufficient. Do not enable policy merely because login succeeds.
4. Verify actual Studio cgroups, user service support, scoped worker enrollment,
   persistent storage allowance and file persistence. Then complete real wake,
   workload, concurrent-start, cancellation, artifact/checksum, idle stop and provider
   confirmation tests. No repeated free entitlement is assumed.
5. Complete authenticated graphical and external task/result acceptance; test controller
   restart and simulated deadline while restoring production timing. Leave Studio stopped.

Shared handoff: `doc_713b5529119b1e5e` (owner-shared), following initial checkpoint
`doc_8d5328db7ad7b779`. No Studio was started and no paid credit was consumed by
this implementation. Full production readiness remains **BLOCKED**, not completed.
