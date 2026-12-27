# Coneale centralized OAuth service

This is the GCP-hosted OAuth 2.1 authorization server for the existing Pi MCP resource. It uses `oidc-provider` (authorization code, mandatory PKCE S256, OAuth resource indicators, CIMD, opaque revocable access tokens, refresh rotation, revocation and discovery) and reuses the existing Morphic owner identity. It does not replace Personal AI bearer tokens or the AI Gateway. Google login is not yet wired into this service; the existing Morphic Google login remains unchanged until the central Google callback is implemented and tested.

## Public identifiers

- Issuer: `https://relay-gcp.bchbenjamin.in/pi`
- Resource: `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp`
- Protected resource metadata: `https://relay-gcp.bchbenjamin.in/.well-known/oauth-protected-resource/pi/mcp/mcp`
- Authorization server metadata: `https://relay-gcp.bchbenjamin.in/.well-known/oauth-authorization-server/pi`
- OIDC discovery: `https://relay-gcp.bchbenjamin.in/pi/.well-known/openid-configuration`
- Authorization: `https://relay-gcp.bchbenjamin.in/pi/auth`
- Token: `https://relay-gcp.bchbenjamin.in/pi/token`
- JWKS: `https://relay-gcp.bchbenjamin.in/pi/jwks`
- Revocation: `https://relay-gcp.bchbenjamin.in/pi/token/revocation`
- ChatGPT registration: CIMD (`https://chatgpt.com/oauth/client.json` or callback-specific document); no DCR endpoint is exposed.

Token metadata advertises `none`, `private_key_jwt`, and `client_secret_basic` (the latter is used solely for the private resource-server introspection client). ChatGPT CIMD currently declares `private_key_jwt` as its preferred method; the provider validates its published JWKS. ChatGPT uses public-client PKCE. The issuer returns RFC 9207 `iss` for stable callback validation. The provider allow-client policy accepts ChatGPT CIMD documents and, only when `CONEALE_WEB_AUTH_ENABLED=1`, the first-party private web client `coneale-web`. That web client is public (`token_endpoint_auth_method=none`), requires authorization-code PKCE S256, accepts only the exact callback `https://ai.bchbenjamin.in/api/hermes/oidc/callback`, and receives only the `openid` scope; it has no resource, API, or refresh-token scopes. Scopes are bounded by `src/policy.js`; `tasks:approve` and `nodes:admin` are never issuable.

## Deployment state

The service is deployed on GCP as `hermes-auth.service`, enabled at boot, and uses the official Node.js 24.22.3 binary under `/opt/node-v24.22.3-linux-x64/`. The systemd drop-in is `/etc/systemd/system/hermes-auth.service.d/20-node24.conf`. Runtime settings and the signing JWKS are root-owned and group-readable only by `hermes-auth` under `/etc/hermes-auth/`.

The existing `hermes-personal-ai` Neon database was backed up at the owner-auth table level and the OAuth migration was applied there. No project was created or modified outside that existing database. Public metadata endpoints are active through the existing Cloudflare Tunnel. Public Nginx explicitly returns 404 for `/pi/token/introspection`; the actual listener is bound only to `100.86.220.83:18084` over Tailscale.

The Pi API handoff is stored in `~/.config/personal-ai/oauth-introspection.env`, mode 0600, until `deployment/install/install-pi-oauth-introspection.sh` completes successfully. Never display or commit any credential values. The Pi updater validates the exact issuer, audience, and Tailscale endpoint and preserves existing legacy tokens.

## Cloudflare

Existing `/pi/*` rule covers the OAuth issuer endpoints. The root discovery paths were verified publicly without an additional exception:

- `/.well-known/oauth-authorization-server/pi`
- `/.well-known/oauth-protected-resource/pi/mcp/mcp`

Do not disable WAF/browser integrity globally. After the Pi update, verify the public MCP `WWW-Authenticate` resource-metadata URL again.

## Verification and rollback

GCP deployment verification: service active and enabled at initial deployment; public authorization-server and protected-resource metadata and OIDC discovery returned HTTP 200. An initial owner TOTP login reached consent. The isolated Node integration suite passed 6/6, including PKCE mismatch rejection, authorization-code exchange, audience-bound introspection, refresh rotation and replay rejection, and access-token revocation; Python introspection unit tests passed 4/4. A production ChatGPT authorization-code exchange and OAuth-authenticated MCP request were not verified in that deployment check. Never log request bodies, authorization headers, codes, tokens, owner credentials, or database URLs.

To roll back, stop/disable `hermes-auth.service`, remove only its Nginx route include, and restore the previous Nginx config. Legacy Personal AI scoped bearer clients remain valid independently. Do not drop OAuth tables until the owner confirms no outstanding grants; an OAuth rollback does not require deleting identity/session tables.

### Consent UI and live source updates

The owner-provided root DESIGN.md is the visual standard. The server-rendered authentication UI uses local CSS and scripts with nonce-based CSP, no third-party assets, human-readable permission descriptions and an explicit denial action.

The November consent-loop incident showed that resource-only scopes were persisted without their corresponding global grants. The latest handler records both sets and rereads the grant before resuming authorization. The integration suite exercises ChatGPT's full resource-only scope request (without openid/offline_access), cancellation, callback state, and the token exchange. A live production retry remains required.

From the normal Pi user, after pulling the tested branch:

    bash deployment/install/deploy-hermes-auth-ui-from-pi.sh

This sends five reviewed source files (`server.js`, `interaction-ui.js`, `pg-adapter.js`, `grant-control.js`, and `policy.js`) plus the updater over Tailscale SSH, backs up installed source, restarts only `hermes-auth.service`, and checks the local health revision `owner-controls-v10`. It preserves the owner identity, Neon database, signing keys, existing OAuth grants, Pi services, Nginx and inference gateway. If the update fails it restores the previous source and checks service readiness. Start a fresh ChatGPT OAuth connection after successful deployment rather than reusing the previous interaction.

### Post-Oracle-migration live verification — 2026-12-03

Oracle is not the OAuth authorization server. Its Personal AI API/MCP
services validate resource tokens using the private GCP introspection path;
the issuer and owner login remain on GCP behind the existing Cloudflare
Tunnel. No `hermes-auth` service or owner TOTP secret is installed on Oracle,
so the migration does not create a second TOTP configuration to drift.

From the Pi, the public authorization-server metadata, protected-resource
metadata and OIDC discovery endpoints returned HTTP 200. The public MCP
endpoint returned HTTP 401 with the advertised resource-metadata
`WWW-Authenticate` challenge when called without a bearer token. This verifies
discovery and the unauthenticated resource challenge only; it does not verify
owner login, consent, callback, token exchange, refresh or an OAuth bearer MCP
request.

The Pi and Oracle clocks report NTP synchronization. The auth implementation
uses a five-attempt rolling five-minute owner-login limit and records login
outcomes in the Neon audit tables. Current GCP rate-limit state, owner
identity environment values, TOTP configuration and sanitized service logs
could not be inspected because Tailscale SSH presented an owner check. No
login attempts were made and no password, TOTP seed, session or grant was
changed. Complete the owner check at
`https://login.tailscale.com/a/l1621a99737c1a4`, then use the existing
verified SSH host configuration to inspect `hermes-auth.service` and its
sanitized journal before attempting a single owner-controlled login. Do not
reset the authenticator or relax the rate limit as a diagnostic shortcut.

## Enable the private `ai.bchbenjamin.in` client

The client is disabled by default. After the Cloudflare Worker and restricted Oracle Hermes ingress are ready, add `CONEALE_WEB_AUTH_ENABLED=1` to `/etc/hermes-auth/hermes-auth.env` on the GCP host and restart `hermes-auth.service`. Verify the OIDC discovery endpoint and complete an owner-only authorization-code + PKCE S256 flow. Do not add a client secret, `offline_access`, or resource scopes for `coneale-web`. To disable the app login again, set the flag to `0` and restart the service; existing app sessions remain valid only until their eight-hour expiry or until the Worker session-signing secret is rotated.
