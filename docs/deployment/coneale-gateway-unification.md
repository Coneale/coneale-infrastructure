# Coneale Gateway: source integration and hostname cutover

Status: **implemented and tested in source; not deployed** (21 December 2026).
This supersedes proposals for a standalone Gateway dashboard on `gateway.bchbenjamin.in`.
It does not describe a completed production migration.

## Product and service boundaries

| Surface | Intended destination | Responsibility |
|---|---|---|
| `coneale.bchbenjamin.in` | Existing static landing Worker | Public Coneale ecosystem website; Open Coneale link |
| `ai.bchbenjamin.in/` | New `coneale-app` Worker | Main authenticated Coneale application |
| `/pi/auth/settings/gateway` | Existing owner console | Settings → Coneale Gateway |
| Existing `/codex`, `/claude`, supported `/v1` endpoints | Separate compatibility service on Oracle | Scoped API-key inference, streamed without buffering/replay |
| Existing relay-gcp issuer and MCP resource | Existing Oracle control plane | Preserve OAuth grants, resource identifiers and connector URLs |

Gateway is a product component within the existing control plane. `services/gateway`
is a pinned Git submodule of `Coneale/ai-agent` and preserves its authorship,
notices and release history. Verify new packages against the Coneale organization
workflow identity and use the recorded workflow identity for historical releases. Use
`git submodule update --init services/gateway` after checkout. A private cross-repo
checkout needs its own authorized read identity; the default CI repository token
must not be assumed to have access. Do not put credentials in `.gitmodules`.
Update the pin only after reviewing and testing the selected component revision.

The landing site currently uses Cloudflare Worker static assets. Its source is under
`apps/coneale-showcase` and includes Pages-compatible response headers. The
`coneale-app` Worker source still forwards the owner console to Oracle's Koa HTML
handlers, including Gateway Settings. Completing the Pages migration requires
moving those browser surfaces to static assets with authenticated same-origin API
handlers, preserving their CSRF and callback contracts. The standalone Gateway
dashboard build is available for fixtures but must not take over the app root or
replace the integrated Settings surface.

Runtime isolation remains mandatory: native GoModel and its compatibility adapter
keep their own service identity, systemd units/slice, `/etc/gomodel` credentials and
`/var/lib/gomodel` data. No shared databases, no gateway access to control-plane
credentials, no dependency on Pi availability, and no combined service restart.
The existing signed release verifier remains authoritative; changing the display
name does not authorize a new signing identity. API model IDs, repository name,
unit names and paths retain their compatibility names.

## What this change actually provides

- A single Gateway entry under Settings, no duplicate top-level Gateway section.
- Read-only authenticated/scoped status from `/v1/gateway/status`, fixed to the
  local adapter. Reported release metadata is bounded and whitelisted. It does
  not claim to verify signatures or provider inference.
- Product-facing Coneale Gateway naming, preserving client identifiers.
- Main-host edge routing, with inference **disabled by default**. Unknown/native
  administration routes are not forwarded. Browser session cookies never reach
  inference; API authorization remains mandatory at the adapter.
- Existing static landing page retained at the Coneale domain. Old console GET
  links redirect to the new app, while existing exact provider callbacks remain
  temporarily supported. Legacy mutations return 410 instead of being replayed.
- Loopback origin route and narrowly scoped SELinux port label for adapter18102.
  Native GoModel administration18101 remains private.

Provider/model/key management is implemented by the subsequent dedicated management
API integration. See [current scope and activation gates](coneale-gateway-management.md).
Its runtime remains unprovisioned; production management is not yet accepted. Existing standalone dashboard source remains as a component and
local reference; do not deploy it over the new main app root.

## Owner deployment sequence

1. Restore CI job admission using existing account/billing controls, without
   purchasing capacity unless separately authorized. Run both repositories'
   required checks. Build release artifacts outside Oracle. Verify exact commits,
   signatures, checksums, architecture and workflow identity independently.
2. Complete the already-authorized gateway-only Turso migration using the owning
   account: ownership boundaries, encrypted backup, isolated restore, preserved
   key/revocation semantics, reconciliation. Never initialize empty production
   state or export unrelated AI_IDA data. Securely authenticate the existing
   Turso/Cloudflare identities on the execution worker; never send tokens in chat.
3. Complete real provider, Codex, Claude Code, Coneale, MCP and OIDC acceptance
   against staging. Preserve the independent emergency inference path. Keep
   initial aggregate MemoryHigh128MiB/MemoryMax192MiB until measurements justify
   changes. Prepare rollback snapshots for data, units, edge, DNS and callbacks.
4. Through existing owner-approved administration, deploy the signed Gateway
   artifact, API route, auth source (including `gateway-settings.js`) and origin
   proxy/SELinux changes. The owner-controls installer now includes the new files.
   Validate Nginx configuration and service permissions before reload; do not
   replace existing routes or restart unrelated Coneale services.
5. In every relevant upstream OAuth registration add the new exact callback
   `https://ai.bchbenjamin.in/pi/auth/connections/oauth/callback` (and the actual
   provider-specific callbacks in use). Retain old callbacks during transition.
   Keep the canonical relay-gcp issuer, audience and MCP resource unchanged.
   Host-only cookies do not migrate: expect one fresh sign-in at the new host.
6. Use the existing authorized Cloudflare identity to deploy `coneale-app` from
   `deployment/cloudflare/coneale-app/wrangler.toml`. It intentionally has no
   automatic domain routes and `GATEWAY_ENABLED=false`. First test on an explicitly
   approved staging route. Snapshot existing ai DNS/Worker/tunnel configuration.
   Bind the new application Worker to ai only during the approved cutover.
   No hostname or billing change is made by this source commit.
7. Deploy the existing landing Worker from `deployment/cloudflare/coneale-admin`
   to the Coneale domain, retaining its Static Assets binding. Preserve the old
   callback compatibility handler until upstream callback migrations are proven.
   Do not attach competing Pages and Worker routes to the same hostname.
8. Only after data reconciliation and all prior acceptance gates pass, enable
   `GATEWAY_ENABLED=true` in the application Worker and activate the verified
   inference route. Test actual streaming/tool continuation, API keys, revoked
   keys, owner login, Settings, CSRF, OAuth return and unrelated MCP integrations.
   Verify mobile/desktop, both themes and restart persistence in production.
9. Observe simultaneous Coneale/Gateway resources and error rates. Roll back
   immediately if isolation, authentication or data integrity fails. Do not
   retire the legacy backend or alter updater activation until acceptance and
   an explicit owner-approved updater policy cover this release.

## Rollback

Restore the previous application/landing Worker versions and recorded ai route/DNS
configuration independently. Restore the previous auth/API/proxy releases and only
reload the affected services. Keep relay issuer/resource identifiers unchanged.
Gateway binary rollback is independent of Coneale. Do not restore a stale database
over newer writes: quiesce and reconcile first. The SELinux rollback script removes
only the adapter port label it installed, preserving existing security policy.
Keep old upstream OAuth callbacks until the new host has passed acceptance.

## Development evidence and outstanding gates

- Gateway: 134 Python tests passed; standalone static dashboard browser fixture passed.
- Owner console: 65 Node tests passed, including new Settings escaping/status tests.
- API/deployment: 24 tests passed. Edge Workers: 18 tests passed.
- Browser: actual headless Chromium source fixtures at390/768/1280px, light/dark;
  captures in `/tmp/coneale-unified-gateway-ui`, inspected locally. These are **not**
  authenticated production acceptance. No production DNS, services or data changed.
- Missing production gates include account authentication, data migration, real
  providers/clients, dedicated OIDC acceptance, Gateway MCP and resource testing.
- Gateway provider/model/key management integration remains engineering work.
