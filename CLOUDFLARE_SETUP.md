# Cloudflare setup

Open [Cloudflare Dashboard](https://dash.cloudflare.com/), select `Bchbenjamin@gmail.com's Account` (`47330b9b7b40a0a10651f61cc391b84f`), and choose **Workers & Pages** or **bchbenjamin.in → DNS → Records**.

## API token permissions required

The active token (`1fd04a3d18eb2672845f10a788d9ffa8`) verifies active (`200`) and reads zone `bchbenjamin.in` (`200`), while `GET /accounts/47330b9b7b40a0a10651f61cc391b84f/pages/projects` returns HTTP `403`. Grant the API token:
- **Account → Cloudflare Pages → Edit**
- **Account → Workers Scripts → Edit**
- **Zone → DNS → Edit**
- **Zone → SSL and Certificates → Read/Edit** (or Workers Custom Domains inventory)

## Public showcase (`coneale.bchbenjamin.in`)

For the public preview use **Workers & Pages → Create application → Pages**. Choose `bchbenjamin/coneale-infrastructure`, select no framework preset, leave **Build command** empty, and set **Build output directory** to `apps/coneale-showcase` with repository root selected. Validate the provider-generated `*.pages.dev` preview before changing the existing DNS record.

Once the preview is accepted, open that Pages project, choose **Custom domains → Set up a custom domain**, and enter `coneale.bchbenjamin.in`. Confirm the generated record and wait for the certificate to become active. Keep the original proxied `AAAA 100::` record and Worker route binding for rollback.

## AI Gateway custom domain (`ai.bchbenjamin.in`)

Probing `https://ai.bchbenjamin.in/health` returned **Cloudflare Error 1000 (`DNS points to prohibited IP`)** because `ai.bchbenjamin.in` is a **Proxied (orange-cloud)** CNAME pointing to `ai-agent-qgm1.onrender.com`, and Render already fronts its origin with Cloudflare (`srv-dbrl0c0m7kps73cib8ag`, free plan, Singapore). To resolve after owner review:
1. In [Render service settings](https://dashboard.render.com/web/srv-dbrl0c0m7kps73cib8ag/settings), verify `ai.bchbenjamin.in` is attached under **Custom Domains**.
2. In Cloudflare DNS for `bchbenjamin.in`, switch the `ai` CNAME (`ai-agent-qgm1.onrender.com`) to **DNS only (grey cloud)** so Render/Cloudflare terminates TLS directly without a proxied CNAME-to-Cloudflare Error 1000 loop (keep the captured DNS record for rollback).

## Private admin & MCP (`agent.bchbenjamin.in`)

`agent.bchbenjamin.in/mcp` currently falls through to Vercel (`404 DEPLOYMENT_NOT_FOUND`). Keep `relay-gcp.bchbenjamin.in/pi/mcp/mcp` active throughout migration until the dedicated `agent.bchbenjamin.in` Worker/Tunnel binding is verified and passes external acceptance.
