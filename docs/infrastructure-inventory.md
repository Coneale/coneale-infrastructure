# Coneale Infrastructure Inventory

Last verified: 2026-12-17 (UTC) from Raspberry Pi (`raspberrypi`), Oracle (`oci-hermes` / `100.124.153.66`), and Oracle Beeper (`oci-beeper` / `100.112.89.6`).

## 1. Compute Nodes & Connectivity

| Node ID / Host | Role | OS / Arch | RAM / Swap | Storage | Reachability (Observed 2026-12-17) |
|---|---|---|---|---|---|
| `oci-hermes` (`hermes-agent`, `100.124.153.66`, VCN `10.0.1.42`) | Authoritative control plane (Personal AI API, MCP, OAuth, maintenance executor, ingress origin) | Linux x86_64 | ~945 MiB RAM, 1.5 GiB swap (782 MiB used) | `/` 25G total, 14G used, 11G free (57%) | Reachable via Tailscale SSH (`oci-hermes`). Private VCN TCP/22 to `10.0.1.152` verified (`VCN_22_OK`). |
| `oci-beeper` (`coneale-tasks`, `100.112.89.6`, VCN `10.0.1.152`) | Second Oracle VM: Beeper headless server + Coneale Tasks | Ubuntu Linux 7.0.0-1015-oracle x86_64 | 951 MiB RAM (324 MiB avail), 2.0 GiB swap | `/dev/sda1` 45G total, 11G used, 34G free (25%) | Public IP `129.225.125.59:22` timed out. Reachable via Tailscale `100.112.89.6` (`opc@100.112.89.6`) and from `oci-hermes` over VCN `10.0.1.152`. |
| `pi5` (`raspberrypi`, `100.73.46.31`) | Primary development, testing, graphical desktop, and execution worker | Raspberry Pi OS Bookworm (`6.18.50+rpt-rpi-2712`, aarch64) | 4.0 GiB RAM (2.4 GiB avail), 2.0 GiB zram swap | `/dev/mmcblk0p2` 57G total, 48G used, 6.8G free (88%). **256 GB external SSD absent (`lsblk` shows only `mmcblk0` and `zram0`).** | Online in control plane (`last_seen` 2026-12-17T02:59:16Z). Wayland compositor `labwc -m` active on `HDMI-A-1` (`1440x900`). |
| `instabox` (`coneale-instabox`, `100.111.133.11`) | Remote x86_64 worker | Linux x86_64 | Unknown (offline) | Unknown (offline) | Offline in Tailscale (last seen 1d ago) and control plane (`last_seen` 2026-12-15T12:40:07Z). |
| `nodaroo` (`dv1.nodaroo.fun:26290`) | Remote host | Unknown | Unknown | Unknown | SSH failed: `No route to host`. |
| `ai-gateway-hermes` (`100.86.220.83`) | Historical GCP AI Gateway node | Linux | Unknown | Unknown | Offline in Tailscale (last seen 8d ago). |
| `lenovo-ideapad-flex-5i` (`100.124.236.96`) / `lenovo-flex-5i` (`100.92.30.35`) | Owner laptop (Windows 11 / Fedora) | Windows / Linux | Unknown | Unknown | Offline in Tailscale (6m ago / 18d ago). |

## 2. Running Services & Ports

### Oracle Control Plane (`oci-hermes`)
- `personal-ai-api.service` (`pai-api`): `uvicorn personal_ai_api.server.app:app --host 127.0.0.1 --port 8000` (source matches `origin/main` `881d053`).
- `personal-ai-mcp.service` (`pai-mcp`): `python -m pai_mcp.server` on `127.0.0.1:8765/mcp` (matches `881d053`).
- `hermes-auth.service` (`hermes-auth`): Node v24.22.3 `/opt/hermes-auth/src/server.js` on `100.124.153.66:18083` (matches `881d053`).
- `coneale-maintenance-executor.service` (`root`): `/usr/local/libexec/coneale-maintenance-executor.py` (Telegram-approved deployment path).
- `coneale-origin-proxy.service` (`nginx`): `127.0.0.1:18087` routing OAuth, `/pi/mcp/mcp`, `/pi/api/`.
- `coneale-cloudflared.service`: Cloudflare tunnel `coneale-oracle-ingress` (`0c1f9bbf-...`, status `healthy`).
- `opc` user units: `coneale-beeper-vcn-tunnel.service` (active), `hermes-gateway-oracle.service` (active, Telegram held for cutover).

### Oracle Beeper / Tasks (`oci-beeper`)
- `beeper-server` (`ubuntu`): `127.0.0.1:23374`, data dir `/home/ubuntu/.beeper/profiles/server/coneale-tasks`.
- `coneale-tasks` (`ubuntu`): `127.0.0.1:18090`.
- `cloudflared` (`ubuntu`): tunnel `coneale-tasks-0260e1a57ba1` (`53989372-...`, status `healthy`).

### Raspberry Pi (`pi5`)
- System units: `personal-ai-api.service` (`127.0.0.1:8000`), `personal-ai-mcp.service` (`127.0.0.1:8765`), `personal-ai-node.service` (polls `127.0.0.1:8000`), `personal-ai-node-oracle-staging.service` (polls `https://hermes-agent.tail7fd6e5.ts.net`), `awarespan-node.service`, `tailscaled.service`, `wayvnc.service`.
  - **Version drift**: Pi `/opt/personal-ai` is an older Nov/Dec snapshot and does NOT match `origin/main` `881d053`.
  - **Dual poller**: Both `personal-ai-node` (local) and `personal-ai-node-oracle-staging` (Oracle) run simultaneously using `node_id=pi5`.
- User units: `gateway-ingress.service`, `personal-ai-ingress-origin.service` (Caddy `127.0.0.1:18080`), `ai-gateway-turso-relay.service`, `hermes-knowledge.service` (`nogon`), `labwc -m`, `rpi-connect.service`, `xdg-desktop-portal-wlr.service`.

## 3. Authoritative Storage Locations (Oracle `oci-hermes`)

- Control-plane SQLite: `/var/lib/pai-api/control-plane.sqlite3` (~42.7 MB, mode `0600`, owner `pai-api`). Counts at audit: `clients=16`, `tokens=18`, `nodes=2`, `tasks=4291` (`completed=3896`, `failed=349`, `expired=33`, `cancelled=12`, `owner_action_required=1`), `audit_events=8930`, `context_documents=126`.
- Auth / Registry encrypted store: `/var/lib/hermes-auth/coneale-mcp-registry.enc`, `same-bot-approvals.json`, `approval-notifications.json`.
- Owner SOUL: `/home/opc/.hermes-pi/SOUL.md` synced to `/var/lib/pai-mcp/owner/SOUL.md`.
- Backup snapshot observed: `/var/backups/coneale/control-plane-oracle-20261204T171717Z.sqlite3`.

## 4. Public Endpoints & Domains

| Endpoint | DNS / Route | Live HTTP Status (2026-12-17) | Notes |
|---|---|---|---|
| `https://coneale.bchbenjamin.in/` | `AAAA 100::` (Cloudflare Worker `coneale-admin`) | `303` -> `/pi/auth/connections` | Only allowlisted auth/connections/sessions routes exposed. |
| `https://coneale-origin.bchbenjamin.in/.well-known/oauth-protected-resource/pi/mcp/mcp` | Tunnel `coneale-oracle-ingress` | `200` | Healthy Oracle tunnel origin. |
| `https://relay-gcp.bchbenjamin.in/.well-known/oauth-protected-resource/pi/mcp/mcp` | `CNAME 46807e1e...cfargotunnel.com` + Worker `coneale-ingress` | `200` | Tunnel `gcp-device-relay` is `down`, but Worker `coneale-ingress` routes `/pi/*` to `coneale-origin.bchbenjamin.in`. |
| `https://tasks.bchbenjamin.in/` | Tunnel `coneale-tasks-0260e1a57ba1` | `200` | Healthy on `oci-beeper`. |
| `https://ai.bchbenjamin.in/health` | `CNAME ai-agent-qgm1.onrender.com` (proxied) | `403` (direct Render origin timed out) | AI gateway production migration to Oracle/GoModel incomplete. |
| `https://hermes.bchbenjamin.in/` | `CNAME 67b9e2c4c73c1a26.vercel-dns-017.com` | `402` | Vercel account/fair-use block. |
| `https://html.bchbenjamin.in/` | `CNAME c91f402df6f55cc3.vercel-dns-017.com` | Pending Pages migration | Blocked on Cloudflare Pages credentials (`wrangler` unauthenticated; API token lacks Pages scope). |

## 5. Installed CLIs & Provider Authentication Status

| CLI | Pi Path | Oracle (`opc`) | Auth Status (Observed 2026-12-17) |
|---|---|---|---|
| `gh` | `/usr/bin/gh` | Not checked/absent | Authenticated as `bchbenjamin` (`repo`, `workflow`, `codespace`, `read:org`, `gist`). |
| `render` | `/home/bchbenjamin/.local/bin/render` | Absent | Installed, **unauthenticated** (`run render login`). |
| `wrangler` | Only in `~/.npm/_npx/...` (missing on PATH) | Absent | `wrangler` OAuth unauthenticated; `~/.config/coneale/cloudflare-api.token` is active for DNS/Tunnels (`zone bchbenjamin.in`), lacks Pages/Workers write scope. |
| `cloudflared` | `/home/bchbenjamin/.local/lib/personal-ai/ingress/cloudflared` (missing on PATH) | System service | Active tunnels on Oracle and `oci-beeper`. |
| `gcloud`, `oci`, `vercel`, `turso`, `neonctl` | MISSING | Absent | Not installed; no credential directories on Pi or Oracle. |
| `google-chrome` | `/usr/bin/google-chrome` | N/A | Installed on Pi; `grim`, `slurp`, `wtype`, `wayvnc`, `labwc`, `hermes-browser`, `hermes-desktop` present. |
