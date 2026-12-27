# Oracle Gateway production deployment

Initial cutover on 27 December 2026. See [Oracle Inference production deployment](oracle-inference-production.md) for the later Inference activation.

At the initial cutover, the Gateway control plane went live on Oracle Hermes and the native Inference candidate was staged on Oracle Tasks.

| Component | Process and listener | Deployment and state |
| --- | --- | --- |
| Gateway | `personal-ai-api.service`, version 0.2.0, `127.0.0.1:8000` | `/opt/personal-ai`, service account `pai-api`, protected `/etc/personal-ai/api.env`, SQLite `/var/lib/pai-api/control-plane.sqlite3` |
| Auth and MCP | `hermes-auth.service` and `personal-ai-mcp.service`, MCP on `127.0.0.1:8765` | `/opt/hermes-auth` and `/opt/personal-ai`; OAuth uses the existing PostgreSQL-backed adapter |
| Oracle ingress | `coneale-cloudflared.service` and `coneale-origin-proxy.service`, Nginx `127.0.0.1:18087` | Existing `coneale-oracle-ingress` tunnel and `/etc/coneale-ingress/nginx.conf` |
| Public Gateway | `coneale-app` Worker, `ai.bchbenjamin.in/*` | `deployment/cloudflare/coneale-app/wrangler.toml`; version `f5ee47ab-fd48-4ea8-9191-717a26aa7cda` at cutover |
| Inference candidate | GoModel v0.2.13 with compatibility and management binaries | `/opt/coneale-inference/releases/03384873133f2826d4b1a334f757829ccada8c8d`, service account `coneale-inference`; candidate has no production listener or active systemd unit |
| Coneale Tasks | `coneale-tasks.service` user unit, `127.0.0.1:18090`, release `ddb22b40ac5e` | `/home/ubuntu/.local/share/coneale-tasks`, including the existing `tasks.db` |

## Verification and dependencies

- `https://ai.bchbenjamin.in/` redirects to the existing console. The sign-in page at `/pi/auth/sessions` and Gateway health at `/pi/api/health` return HTTP 200. Local Gateway health is `http://127.0.0.1:8000/health`.
- The issuer remains `https://relay-gcp.bchbenjamin.in/pi`. OAuth and OIDC discovery and JWKS return the same JSON through the canonical issuer and new Gateway ingress. The registered `portfolio-agent` client reached its sign-in page with S256 PKCE and the existing callback. An unregistered redirect returned 400. The authenticated owner session and token exchange still need an interactive test. The public introspection path returns 404.
- The Gateway API restarted and reopened the same SQLite file. A consistent snapshot at `/var/backups/coneale/control-plane-pre-ai-ingress-20261227T125703Z.sqlite3` passed SQLite integrity checking. Auth configuration, keys, and database were preserved.
- The candidate signature and artifact checksums were verified against the published GitHub workflow. Smoke tests on Tasks ran through systemd with loopback-only traffic, a 75% CPU quota, 128 MiB MemoryHigh, and 192 MiB MemoryMax. The synthetic backend passed 40 concurrent-batch requests, provider fallback, API key enforcement, completion and SSE protocols, and restart persistence. The test processes exited at completion.
- Turso `aiida` contains 13 active encrypted provider records. The existing encrypted Gateway snapshot passed isolated restore and integrity checks. The archive key is separate from the legacy application master key. Recover the original `GATEWAY_MASTER_KEY` and gateway-scoped database deployment configuration from the owning deployment or its secret store. Then run the existing credential preflight, reconcile legacy API and data behavior, and validate real provider requests and Gateway-to-Inference routing before enabling public Inference. The Worker currently returns 503 for inference paths.
- The landing page and public Tasks returned 200 after cutover. The frontend hostname `chat.bchbenjamin.in` returned the same Vercel 404 before and after.

## Rollback

Remove only the `ai.bchbenjamin.in/*` route for `coneale-app` if the hostname must revert to its previous state. The existing Render CNAME was retained and returned Cloudflare error 1000 before this deployment. The protected pre-change snapshot is `~/.local/state/coneale-gateway-migration/ai-before-20261227T125652Z.json` on the Pi. For a later Worker regression, roll back the Worker version independently of the route. The Oracle origin, tunnel, auth service, and database require no rollback for this edge change. Keep the SQLite backup for recovery and reconcile writes before any restoration.
