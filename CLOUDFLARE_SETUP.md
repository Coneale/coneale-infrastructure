# Cloudflare setup

The `bchbenjamin.in` zone is managed in the owner's Cloudflare account. The existing protected token is stored on the Pi at `~/.config/coneale/cloudflare-api.token`; do not print it, commit it, or copy it into chat.

For the Coneale public site and its admin callback routing, the deployment needs **Account → Workers Scripts → Edit**. Zone DNS permissions are needed only for explicit DNS changes. Cloudflare Pages permissions are not required for the Coneale public site because it is served by the existing Worker Static Assets binding.

## Public Coneale website — `coneale.bchbenjamin.in`

The public website is `apps/coneale-showcase`. It is deliberately separate from the personal portfolio at `bchbenjamin.in` and from the authenticated applications. The existing Cloudflare Worker custom-domain inventory confirms `coneale.bchbenjamin.in` is attached to production Worker `coneale-admin` in zone `bchbenjamin.in`.

`deployment/cloudflare/coneale-admin/wrangler.toml` binds `apps/coneale-showcase` as `ASSETS`. The Worker serves `/`, the stylesheet, JavaScript and favicon from this binding. Only `/pi/auth/*` is handled first by the Worker for the restricted legacy callback/admin routing. Do not create a separate Pages project or a competing Worker route for this hostname.

Deploy the reviewed Worker from the infrastructure repository root:

```sh
cd deployment/cloudflare/coneale-admin
wrangler deploy --config wrangler.toml
```

The deployment identity must use the protected local Cloudflare token with Workers Scripts Edit. After deployment, independently verify that `/`, `/showcase.css`, `/showcase.js` and `/favicon.svg` return successful static responses; confirm that `/pi/auth/*` still follows the intended restricted routing. The root must not redirect to the private admin console or to the personal portfolio.

## AI Gateway — `ai.bchbenjamin.in`

The current record is a proxied CNAME to `ai-agent-qgm1.onrender.com`. Cloudflare returns Error 1000, and the old Render origin currently returns `404` with `x-render-routing: no-server`; the original service is not present in the connected Render workspace. Turning the record DNS-only would therefore expose a dead Render origin, not restore the Gateway. Restore and validate the real backend, its existing data/authentication and health first; only then update the hostname to that verified origin.

## Private app and MCP — `agent.bchbenjamin.in`

The hostname currently falls through to a Vercel `DEPLOYMENT_NOT_FOUND` response. Keep the existing `relay-gcp.bchbenjamin.in/pi` ingress and OAuth resource metadata available until the dedicated private app/tunnel binding is deployed and passes external OAuth, MCP and authorization checks. Do not point the private application hostname at the public showcase.

## Other hostnames

- `tasks.bchbenjamin.in` remains the independent Coneale Tasks application.
- `bchbenjamin.in` remains the personal portfolio and must not be repurposed as the Coneale public site.
- `relay-gcp.bchbenjamin.in` remains the legacy ingress during the private-app migration.
