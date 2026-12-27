# Temporary node setup

Short-lived foreground enrollment is supported for temporary Fedora KDE and Windows 11 laptops without creating permanent startup services.

## Short-lived foreground laptop enrollment (recommended for temporary devices)

1. Connect Tailscale on the laptop and obtain a short-lived node token via `POST /v1/nodes/temporary-enroll` (requires `nodes:admin`, bounded TTL 300–86400 seconds, and explicit `allowed_modes`: `AUTOMATIC`, `BROWSER_ONLY`, and/or `FULL_DESKTOP`).
2. Run the foreground launcher from a clean checkout without installing systemd units or Windows Scheduled Tasks:
   `python3 deployment/install/enroll-temporary-worker.py --controller https://<controller-url> --node-id <temp-node-id> --ttl-seconds 3600 --mode BROWSER_ONLY`
3. Enter the temporary `pai_node_...` token at the hidden prompt. The launcher keeps credentials in a `0700` temporary directory, sends heartbeats while active, exits automatically on expiry or `DELETE /v1/nodes/{node_id}` revocation, and removes the temporary directory on exit.

## Permanent worker enrollment (optional, independently approved)

For an independently approved **permanent** Fedora enrollment, use the reviewed checkout as a regular user, connect Tailscale, and run `bash deployment/install/enroll-linux-worker.sh NODE_ID VERIFIED_CONTROLLER_API_URL`. Enter the matching node credential at its hidden prompt. Check `systemctl --user is-active personal-ai-worker.service` and confirm the expected node in Devices. Stop its local service with `systemctl --user disable --now personal-ai-worker.service`.

For an independently approved **permanent** Windows enrollment, connect Tailscale and run `deployment/install/enroll-windows-worker.ps1 -NodeId NODE_ID` in a non-elevated PowerShell session. Enter the matching node credential at the secure prompt. Verify the node appears in Devices and the `HermesWorker-NODE_ID` scheduled task is running. Use the checked-in [stop helper](deployment/install/stop-windows-worker.ps1) and revoke the credential centrally when retiring the enrollment.
