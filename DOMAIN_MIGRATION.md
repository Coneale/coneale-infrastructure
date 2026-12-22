# Domain migration

| Hostname | Current observation | Required binding | TLS and rollout |
|---|---|---|---|
| `agent.bchbenjamin.in` | Public HTTPS reaches Vercel and reports `DEPLOYMENT_NOT_FOUND`. Cloudflare returned no exact DNS record. The public resolution follows its DNS-only wildcard A records. | Verified private app and same-origin MCP on `/mcp`. Provider-generated DNS target pending an accepted deployment. | Verify SNI, authorization metadata, issuer, audience, PKCE, host-specific sessions and Streamable HTTP before migrating clients. |
| `coneale.bchbenjamin.in` | Confirmed Cloudflare Worker custom domain for production `coneale-admin`; root currently returns a legacy 303 because the deployed Worker is stale. | Deploy the reviewed `coneale-admin` Worker with `apps/coneale-showcase` bound as Worker Static Assets. The homepage is a public Coneale site, separate from the personal portfolio and private app. | Preserve the existing custom-domain binding and `/pi/auth/*` callback routing; verify root and all static assets after deploy. No separate Pages project. |
| `relay-gcp.bchbenjamin.in` | Proxied Cloudflare Tunnel records and `coneale-direct-ingress` routes for `/pi` and legacy MCP discovery. | Continue legacy ingress during migration. | Keep the resource URL and audience intact. |
| `ai.bchbenjamin.in` | Proxied Render CNAME. Root returned 403. | Gateway origin and authorization need verification. | Keep serving from the existing record while diagnosing origin access. |
| `tasks.bchbenjamin.in` | Proxied Cloudflare Tunnel CNAME. Root returned 200. | Continue the independent Coneale Tasks binding. | Existing HTTPS. |
| `bchbenjamin.in` | Portfolio returned 200. | Continue the independent portfolio binding. | Existing HTTPS. |

Cut over agent administration alongside the legacy service. Verify the OAuth callback, permissions, approved messaging test, workflow continuation and separate client tool invocation. Keep the old ingress until active clients have migrated. Retain the previous Worker versions and routes before changing either hostname.
