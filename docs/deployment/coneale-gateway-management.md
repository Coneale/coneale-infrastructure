# Gateway management integration — 21 December 2026

## State and boundaries

**IMPLEMENTED / TESTED locally; not production deployed.**
Gateway source commit7354d84 introduces the isolated management service. Infrastructure
pins it under services/gateway. Both source checkouts are now on main. The old local
infrastructure main tip was preserved as local-preserved/main-before-gateway-20261221;
unrelated ingress-script edits and other worktrees were left untouched.

Settings now provides Providers, Models, Routes, Keys, Usage, Failures, Health and
Releases. Provider edits preserve stored credentials; models are registered on their
provider; routes support ordered failover/round-robin, session affinity and editable
priorities. Keys support issue, replacement-before-revocation rotation, revocation,
model allowlists and non-administrative API-access permissions. A one-token inference
test requires an explicit owner checkbox and may consume the provider's quota.

Coneale auth validates its existing owner session, same-origin and CSRF before
contacting Gateway. `gateway-client.js` accepts named operations only and uses a
private service-token file on numeric loopback18103. The service uses a different
native GoModel management credential. No provider/native-admin/service secret enters
HTML or browser storage. A newly issued inference key is displayed once in a no-store
response; it is never placed in the session, URL, memory checkpoint or key list.
Both services audit operation metadata only, with correlation IDs and no payloads.

The database, encryption key, provider credentials, runtime identity and signed-release
lifecycle remain Gateway-owned. No new database was introduced. No extra public
management listener, origin route or general native-admin proxy was added.

This unified owner console uses the existing Coneale owner authentication. The earlier
separate-dashboard OIDC-client proposal is superseded; a second dashboard login/client
is not required for the Settings page. Actual new-host owner login/logout/callback
acceptance remains mandatory. CLI inference keys remain independent.

## Installation and rollback gates

1. Restore main Gateway CI admission and verify its exact signed artifact before any
   production installation. New release payload includes gateway-management, covered
   by the same checksummed manifest and independently pinned Sigstore identity.
2. Authenticate the **owning Turso account** on Pi5 using `turso auth login` (or the
   supported `--headless` login), without posting tokens in chat. After account/org
   verification, scope all inventory/backup/restore/migration to proven gateway-owned
   records. No new data authorization is needed; existing owner consent is explicit.
3. Finish authoritative backup restoration, provider/key reconciliation, real provider
   and client tests. Do not replace production with a synthetic or empty database.
4. Stage the signed native unit/service on Oracle through the approved maintenance
   mechanism. Provision the gateway-management Unix identity and the protected service
   token/native admin key according to services/gateway/deployment/gomodel/management/README.md.
   The auth LoadCredential drop-in template is in deployment/oracle/gateway-management.
   Verify service credential readability under the actual systemd sandbox; never copy
   provider credentials or the native admin key into the auth environment.
5. Deploy auth source including gateway-client.js and gateway-settings.js via the
   existing control-plane updater allowlist. Apply the credential drop-in only after
   the management service is staged. Test real owner login, CSRF, provider/key writes,
   failure states and native/client authorization before public cutover.
6. Complete the ai/coneale hostname cutover in the companion unification runbook.
   Cloudflare MCP currently permits authenticated inspection; Wrangler login is not
   a mandatory prerequisite when the authorized connected API can perform the operation.
   Preserve previous Worker versions, DNS records, tunnel config and OAuth callbacks.

Rollback: restore the prior auth release and remove only its management-token drop-in,
restart auth independently; restore the previous signed Gateway binaries and unit set.
Retain Gateway data/encryption material. Never restore stale SQLite over newer writes
without quiescing/reconciling them. Original control-plane, Beeper and Tasks are unaffected.

**Remaining engineering:** Releases shows the installed manifest and approval link but
cannot yet request/install/roll back a Gateway release. The deployed maintenance contract
has control-plane, Tasks, Beeper and native-profile actions, no Gateway action. Provision
and test an exact-repository/revision/run/manifest-bound action with backup and automatic
rollback before enabling this function. Do not substitute management API root execution,
self-issued approval, an unsigned binary or a misleading working button. Advanced
service-account provider configuration remains a reviewed configuration release operation.

## Acceptance evidence

- Gateway134 Python regressions; Go management8 tests plus compatibility tests and vet.
- Packaged native v0.2.13 plus management binary: actual HTTP CRUD, credential-preserving
  edit, alias/inference fixture, key permissions/revocation, native-admin denial,
  management+native restart and SQLite integrity passed in a loopback-only namespace.
  Test artifacts match UPSTREAM.lock.json; unsigned upstream is used only as a fixture.
- Pi process peak after controlled restart: native65120KiB, management9776KiB.
  These are synthetic Pi figures, not Oracle capacity or real-provider acceptance.
- Local ARM64 race runtime cannot start on47-bit VMA; ordinary tests/vet passed.
  AMD64 CI runs race detection, blocked if GitHub refuses runner admission.
- Auth69 Node tests passed, including actual HTTP owner-session/CSRF/cross-origin
  tests. Worker18 tests passed. Browser captures from the authenticated **synthetic**
  owner HTTP server at390/768/1280px, light/dark, inspected locally. Captures are
  /tmp/coneale-management-auth-pages; not production screenshots or upstream acceptance.

## Fresh dependency inspection

| Component | Observation | Next operation / owner dependency |
|---|---|---|
| Oracle | API/MCP/auth active; gomodel and compat inactive; no18101/18102 listener; staging directory retained | Signed staged install after data/approval gates |
| Oracle capacity | 945MiB RAM,292MiB available,753MiB swap used,9.6GiB root free | Keep combined128/192MiB slice; measure real combined load |
| Cloudflare | ai proxied CNAME -> ai-agent-qgm1.onrender.com; no ai Worker route or custom domain; current health403/Error1000 | Replace obsolete route only after staged acceptance; do not blindly disable proxying |
| Cloudflare access | Connected account successfully read zone, DNS, Worker routes/scripts/custom domains; CLI Wrangler not logged in | No owner Cloudflare login requested solely because CLI is logged out |
| Render | Existing CLI login works; only advertised My Workspace has six services, none the old Gateway | Legacy Render identity unavailable; no unrelated service inspected/changed beyond inventory metadata |
| Turso | CLI logged out | Owner identity verification in the account actually owning aiida, then gateway-only migration |
| Instabox | Node offline, Tailscale last seen2026-12-15T12:56:41Z; Oracle ping timed out | Optional worker; requires host/provider power/network recovery if desired, not on Gateway critical path |

Error1000 is an edge DNS/origin failure, not an application401. The saved record still
points to the obsolete Render origin; Cloudflare docs list prohibited-origin/CNAME and
SaaS custom-host causes. Actual Render custom-host state is unavailable, so no specific
SaaS-account cause is claimed. Official diagnostic reference:
https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1000/

No production data, DNS, Worker route, service activation, OAuth grant or account session
was modified in this continuation. No backup/migration, signed new release, real-provider
acceptance or public cutover is falsely marked complete.

Fresh signed-build attempt: Gateway source7354d8459cbe9bf0dd26249546a853344685112c
triggered workflow50790071303. The source-build job failed **before any steps**;
check156737781971 reports: recent account payments failed or spending limit needs
increase, check Billing & plans. Required CI50790071420 and compatibility50790071462
also failed; publication50790105684 skipped. This is runner admission, not an observed
compiler/test failure. No spending settings or signing identity were changed. Owner
must resolve existing account admission (without being asked to buy infrastructure)
and rerun the main workflows; no unsigned substitute is approved for installation.
