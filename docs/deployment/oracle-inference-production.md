# Oracle Inference production deployment

Coneale Inference runs on `coneale-tasks` as `coneale-inference.service` under the `coneale-inference` account. The active release is Coneale/ai-agent commit `03384873133f2826d4b1a334f757829ccada8c8d` under `/opt/coneale-inference/legacy/`, selected by `/opt/coneale-inference/current`. It uses CPython 3.11, one Uvicorn worker on `127.0.0.1:18082`, and the existing Turso `aiida` database. The versioned release contains `deployed-dependencies.txt`.

The GoModel v0.2.13 package remains available in `/opt/coneale-inference/releases/`. Its compatibility adapter lacks legacy audio and stateful cross-provider continuation behavior. The Python release preserves the existing cloud database, client key validation, provider priorities, fallback, tool state and API paths.

The root-owned `/etc/coneale-inference/inference.env` is mode 0600. The service uses the recovered `GATEWAY_MASTER_KEY` and existing Turso environment from the Inference checkout. Its startup preflight verifies active encrypted providers and client key hashes against Turso. The service waits for local HTTP health before reporting active. The journal records service lifecycle, preflight counts, inference timings, and logger names for warnings. Access logs and raw application stdout and stderr are suppressed. The service starts automatically, restarts on failure and limits production inference to one CPU and 440 MiB.

## Request flow

The `coneale-app` Worker on `ai.bchbenjamin.in/*` forwards the documented inference endpoints to the existing Oracle tunnel origin using a dedicated origin secret. The Oracle Hermes Nginx proxy verifies the origin credential and passes only the routes in `origin-inference-map.conf` to the Tasks peer socket at `100.112.89.6:18102`. The socket accepts the Hermes Tailscale address and forwards to loopback. Client bearer authentication stays with Inference. An origin connection without the Worker credential returns 404.

The canonical OAuth issuer is `https://relay-gcp.bchbenjamin.in/pi`. Its separate `coneale-direct-ingress` Worker has no bindings and serves the `/pi`, `/pi/*`, and two exact OAuth well-known routes. It forwards discovery, JWKS, authorization, tokens and protected MCP/API requests to `coneale-origin.bchbenjamin.in`, then Oracle Hermes Nginx and the existing auth or control-plane service. The proxied relay DNS record still names the legacy GCP tunnel, which is down. The hostname root currently returns 530. The route Worker remains required by existing issuer clients.

## Checks

- Local Inference liveness is `GET /health`. Authenticated `GET /codex/v1/models` verifies readiness and database-backed API key recognition. Anonymous model discovery returns 401.
- The service restarted with a new PID and resumed health. The startup preflight authenticated 13 provider credentials. All three active client keys retained their original hashes.
- An authenticated request through Hermes completed with provider 9 after earlier providers returned upstream 403, 503 and 404. The existing priority and cooldown policy selected the fallback.
- Public Gateway health is `/pi/api/health`. Public Inference health is `/health`. Public authenticated Chat Completions returned 200, and the root compatibility path streamed a complete SSE response with `[DONE]`. The Oracle Gateway API kept its existing process during Inference activation.
- OAuth discovery and JWKS matched through the canonical and Gateway hostnames. The existing `portfolio-agent` client reached its TOTP page using S256. An unregistered redirect returned 400. Successful owner sign-in and code exchange require completing the existing client sign-in in the browser.

## Recovery

The verified, freshly restored encrypted Turso snapshot is `~/.local/share/coneale/backups/aiida-before-inference-activation-20261227.enc` on the Pi. Its archive key is separate from the application master key. Retain both in their existing protected locations.

1. Roll back only `coneale-app` to version `f5ee47ab-fd48-4ea8-9191-717a26aa7cda` to suspend public Inference and preserve the Gateway console. The Inference-enabled version is `25baee66-fd45-4479-85f4-3fb9a4b9559d`.
2. On Oracle Hermes, restore `/etc/coneale-ingress/nginx.conf` from `/var/backups/coneale-ingress/inference-nHBJyP/nginx.conf` and reload `coneale-origin-proxy`. The backup directory also contains the directory ACL and records the SELinux label added for TCP 18102. Restore those only if removing the transport permanently. Preserve the Nginx directory traversal ACL until the final reload completes.
3. On Tasks, disable and stop `coneale-inference-peer.socket`, `coneale-inference-peer.service`, and `coneale-inference.service`. Keep the release and protected config for recovery.
4. Leave Turso in place when rolling back traffic or code. Reconcile writes made after the snapshot before restoring any production data.
