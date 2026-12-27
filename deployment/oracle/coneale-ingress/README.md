# Direct Oracle ingress for Coneale

This is a dedicated, outbound-only Cloudflare Tunnel origin for Coneale. It
does not replace or reconfigure the GCP tunnel. The existing issuer and public
resource identifiers stay on `relay-gcp.bchbenjamin.in`; the direct tunnel
uses a separate origin hostname (`coneale-origin.bchbenjamin.in`) so the
existing `/gateway/*` and portfolio routes can remain on GCP.

## Request flow

```text
Client -> Cloudflare route Worker (`/pi/*` and the two OAuth metadata paths)
       -> dedicated Oracle tunnel hostname
       -> loopback Nginx origin router :18087
       -> OAuth :18083, MCP :8765, Personal AI API :8000, or native Hermes API :8642
```

The Worker rejects all other paths and never retries requests. Nginx binds
only to `127.0.0.1`, passes MCP/OAuth headers, disables response buffering for
streaming, maps `/pi/mcp/mcp` to `/mcp`, strips `/pi/api/` for the API, rejects
token introspection, and returns 404 for all unlisted paths. The tunnel token
is a separate connector credential and does not replace application OAuth.

## Stage and cutover gates

1. Provision a named, remotely managed Cloudflare Tunnel `coneale-oracle`.
   Publish `coneale-origin.bchbenjamin.in` to `http://127.0.0.1:18087` and
   install its connector token at `/etc/coneale-ingress/tunnel.token` as
   `root:cloudflared`, mode `0640`. Never put the token in shell arguments,
   terminal output, logs, repository files, or chat.
   Public DNS currently resolves this name to `64.29.17.65` and
   `216.198.79.1`; the available Cloudflare OAuth credential cannot read DNS
   records, so inspect the exact record before writing. Replace only an exact
   `coneale-origin` record if one exists; otherwise create the tunnel CNAME.
   Do not alter wildcard, `relay-gcp`, Gateway, or portfolio records.
2. Deploy this origin router and start the connector. Verify the origin
   hostname’s HTTPS TLS and tunnel health before changing any existing route.
3. Deploy `worker.mjs` using `wrangler.toml`. Add only the declared
   `relay-gcp.bchbenjamin.in` paths to the Worker. Do not alter the hostname's
   DNS record. The Worker sends Coneale paths to the Oracle origin. All
   unmatched paths, including `/gateway/*`, continue through the existing GCP
   DNS/tunnel route.
4. Update the existing `coneale-admin` Worker upstream only after the direct
   OAuth and MCP routes have passed acceptance. Its public domain and owner
   sessions remain unchanged.
5. Verify public metadata, MCP challenge, existing OAuth login/consent and
   token exchange, MCP discovery, one authenticated Pi task, admin login and
   the GCP Gateway route. Keep the old GCP configuration for rollback.
6. Remove only the GCP `/pi` relay routes after all clients and OAuth flows
   pass via the Oracle route. Keep GCP `device-access-cloudflared` and
   `device-access-proxy` services if `/gateway/*` or portfolio still uses them.

Cloudflare Tunnel creation requires Cloudflare Tunnel Edit permission, and
publishing its hostname requires DNS Edit. These are separate from Wrangler's
Worker script and route scopes. Do not use a broader token or disable the
Cloudflare WAF to work around a missing permission.

## Install and verify

Install the Oracle Linux Nginx package and Cloudflare's signed `cloudflared`
RPM. Build the small SELinux module on Pi5 with `build-selinux-policy.sh`,
transfer the resulting artifact securely, and install it on Oracle with
`sudo bash install-selinux-policy.sh /path/to/coneale_ingress.pp`. This gives
the Nginx domain outbound connect permission only to TCP 8000, 8765 and 18083;
it does not enable the broad `httpd_can_network_connect` boolean. Then transfer
this directory and run:

```sh
sudo bash install-origin.sh
```

The origin service is persistent and loopback-only. The connector is enabled
only when the protected token file exists. Run `sudo bash verify-origin.sh`
after each restart. The test checks metadata responses, the MCP 401 challenge,
private introspection rejection, exact-origin/bearer checks for the private app Hermes routes, deny-by-default routing, and listener scope.

## Rollback

First remove or disable only the new Cloudflare Worker route patterns, so the
existing DNS/tunnel path resumes handling the original hostname. Restore the
previous `coneale-admin` Worker version if it was changed. Do not delete the
new tunnel while investigating. On Oracle, use the latest root-only snapshot
under `/var/backups/coneale-ingress/`, restore `/etc/coneale-ingress` and the
two unit files, run `systemctl daemon-reload`, and restart only the origin
service. The GCP AI Gateway and portfolio are not changed by this rollback.
