# Temporary node setup

Short-lived enrollment for Fedora KDE and Windows 11 is pending. The existing installers configure persistent worker startup.

For an independently approved **permanent** Fedora enrollment, use the reviewed checkout as a regular user, connect Tailscale, and run `bash deployment/install/enroll-linux-worker.sh NODE_ID VERIFIED_CONTROLLER_API_URL`. Enter the matching node credential at its hidden prompt. Check `systemctl --user is-active personal-ai-worker.service` and confirm the expected node in Devices. Stop its local service with `systemctl --user disable --now personal-ai-worker.service`.

For an independently approved **permanent** Windows enrollment, connect Tailscale and run `deployment/install/enroll-windows-worker.ps1 -NodeId NODE_ID` in a non-elevated PowerShell session. Enter the matching node credential at the secure prompt. Verify the node appears in Devices and the `HermesWorker-NODE_ID` scheduled task is running. Use the checked-in [stop helper](deployment/install/stop-windows-worker.ps1) and revoke the credential centrally when retiring the enrollment.
