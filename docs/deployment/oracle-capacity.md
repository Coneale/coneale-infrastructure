# Oracle capacity and Gateway placement

The authoritative controller is `hermes-network-vnic`. Collect diagnostics through the pinned `oci-hermes` alias in the operational runbook. Production changes go through the owner-approved maintenance executor. Keep builds and test workloads on a separate worker.

## Oracle swap maintenance

Deploy the reviewed control-plane release containing the swap actions through the existing `deploy_hermes_control_plane` workflow. After recording the installed release and confirming production health, submit a separate `owner_maintenance` task on `oracle`. Its payload contains exactly `action` and `release`. Use `activate_oracle_extension_swap` and the full reviewed SHA that contains the installer. Approve the exact task through Telegram and wait for its terminal result.

The action allocates a 4 GiB file on the existing XFS volume at `/var/oled`, requiring an additional 5 GiB of free space after allocation. The file is mode 0600 and the installer verifies that its live priority is lower than each existing device. Linux assigns automatic priorities, so recheck priority after a reboot. The fstab backup is root-only under `/var/backups/coneale-swap/`. Capture `swapon --show --bytes`, `/proc/swaps`, `free -m`, the swap entries in fstab and the five essential service states after the task. Existing swap stays enabled during activation and rollback.

Submit `deactivate_oracle_extension_swap` with the same reviewed release for independent rollback approval. The action removes only the dedicated swap and its fstab entry. It refuses removal while the file has resident pages. If an action times out or rollback is deferred, verify the kernel state, file and fstab before submitting any follow-up. Preserve unrelated fstab edits.

The kernel may report `/coneale-capacity.swap` in `/proc/swaps` after the one-shot service's private mount namespace exits. Verify the canonical file at `/var/oled/coneale-capacity.swap` and its fstab-generated systemd swap unit before using that entry's utilization for rollback.

## Gateway placement gate

Use the lowest observed physical `MemAvailable` during representative Coneale activity. Subtract the measured Gateway cgroup peak, incremental ingress and authentication overhead, and at least 128 MiB of emergency headroom. Include paging, I/O, CPU steal and provider concurrency in the acceptance test. Keep Gateway on the verified source if any margin or restore gate fails.

On 23 December 2026 Oracle had 945 MiB physical RAM, 296 MiB available in the initial inventory, and approximately 762 MiB of existing swap in use. Reserving the proposed Gateway slice maximum of 192 MiB left about 104 MiB before ingress overhead, at least 24 MiB below the required reserve. This screen does not replace a load measurement for the signed release. The data volume had about 20 GiB free. The current landing Worker served HTTPS, and the main application hostname still pointed at the legacy Render origin. The controller's OAuth issuer was independently reachable.

## Routing and rollback

```mermaid
flowchart LR
  Browser --> Landing["Coneale landing Worker"]
  Browser --> App["Application Worker after cutover"]
  Client["Gateway API client"] --> App
  App --> Tunnel["Existing Oracle Tunnel"]
  Tunnel --> Origin["Oracle loopback reverse proxy"]
  Origin --> Auth["Coneale auth and owner Settings"]
  Origin --> Adapter["Gateway compatibility adapter"]
  Adapter --> Gateway["Isolated Gateway runtime and SQLite"]
  Client --> Issuer["Existing canonical OAuth issuer"]
  Issuer --> Ingress["Existing direct ingress Worker"]
  Ingress --> Tunnel
  Source["GCP Gateway and separate relay"] -. "Preserve for rollback" .-> Client
```

Cloudflare owns static assets and public routing. Keep Gateway and administration credentials server-side. Confirm current Workers, Pages, DNS and both tunnels in the authenticated account. Keep old callback registrations until the new app origin is accepted. The GCP relay tunnel has separate routes from the Gateway service, so a Gateway migration alone cannot authorize GCP retirement.

Record and verify the source archive and protected key copy before moving data. Rehearse restore separately, reconcile all Gateway-owned tables and records, then verify signed binaries, live resource margin, authenticated provider streaming, callbacks and MCP. Keep the previous Worker revisions, route and DNS configuration, and the GCP source until a rollback drill and owner acceptance. For database rollback, quiesce and reconcile writes before changing the active origin.

See [Gateway placement and hostname migration](coneale-gateway-unification.md) and the [operational runbook](../operational-runbook.md).
