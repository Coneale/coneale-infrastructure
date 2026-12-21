# Coneale public showcase

This directory is the public, static Coneale website. It has no build step, sign-in requirement, connection to the private control plane, or production-data dependency.

## Production routing

The `coneale-admin` Cloudflare Worker serves this directory through its Static Assets binding. The public root (`/`) and local assets (including the SVG favicon) are served as static content. Only `/pi/auth/*` is configured to run through the Worker first; those requests are forwarded to the private Oracle-hosted owner console after strict method, path, cookie, query, and redirect checks.

The **Open Coneale** link enters `https://ai.bchbenjamin.in/`, the separate
main authenticated application. Public content stays static. Legacy console GET
links redirect to the new app; existing exact OAuth callbacks remain temporarily
served for grant continuity. Legacy console mutations fail explicitly instead of
being replayed. See [cutover requirements](../../docs/deployment/coneale-gateway-unification.md).
These are source changes; the hostname cutover requires an approved deployment.

## Deploy

From the repository root:

```sh
cd deployment/cloudflare/coneale-admin
wrangler deploy --config wrangler.toml
```

The Cloudflare API token must have **Workers Scripts:Edit** on the account configured in `wrangler.toml`. The token is a local secret and must never be committed. This hostname is served by the Worker Static Assets binding; do not attach a separate Pages project to the same hostname.

For local preview, run `wrangler dev --local --config wrangler.toml` from the Worker directory. The private `/pi/auth/*` origin check intentionally remains bound to the production hostname; route behavior is covered by `worker.test.mjs`.
