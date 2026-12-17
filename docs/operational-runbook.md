# Coneale Operational Runbook

## 1. Authorized Production Deployment Path

Oracle `oci-hermes` updates MUST use the Telegram-approved `coneale-maintenance-executor.service` (`owner_maintenance` task on `target_node="oracle"`):
1. Commit and push reviewed changes to `bchbenjamin/coneale-infrastructure` `main` and verify CI passes.
2. Submit an `owner_maintenance` task (`deploy_hermes_control_plane`, full 40-char `main` commit SHA).
3. Owner approves the single Telegram message within 15 minutes.
4. `coneale-maintenance-executor.py` fetches the commit from GitHub, verifies archive integrity, backs up production state, runs `deployment/oracle/update-owner-controls.sh`, verifies health, and rolls back automatically on failure.

## 2. Node Access & Diagnostics

- **Oracle Control Plane (`oci-hermes`)**: `ssh oci-hermes` (Tailscale `100.124.153.66`, host key alias `10.0.1.42`).
  - Services: `sudo systemctl status personal-ai-api personal-ai-mcp hermes-auth coneale-maintenance-executor coneale-origin-proxy coneale-cloudflared`
  - DB path: `/var/lib/pai-api/control-plane.sqlite3`
- **Oracle Beeper / Tasks (`oci-beeper`)**:
  - From Pi: `ssh -i ~/.ssh/oci-beeper.key opc@100.112.89.6` (Tailscale; public IP `129.225.125.59` currently times out).
  - From `oci-hermes`: private VCN `10.0.1.152` (Beeper tunnel on `127.0.0.1:23374`).
- **Raspberry Pi (`pi5`)**:
  - Wayland desktop check: `WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000 wlr-randr`
  - System worker services: `systemctl status personal-ai-node personal-ai-node-oracle-staging`
  - Note: Avoid running heavy builds on Oracle (945 MiB RAM); execute builds and test suites on `pi5` or CI.

## 3. Baseline Test Execution (Pi)

```bash
PAI_DB_PATH=/tmp/pai-ci.sqlite3 /opt/personal-ai/.venv/bin/pytest -q
node --test deployment/gcp/hermes_auth/test/*.test.js
node --test deployment/cloudflare/coneale-admin/worker.test.mjs
```

## 4. Backup & Recovery

- See [docs/deployment/recovery-runbook.md](deployment/recovery-runbook.md) and [docs/recovery/backup-restore-guide.md](recovery/backup-restore-guide.md).
- Always run `sqlite3 ... ".backup ..."` or `deployment/backup/control-plane-snapshot.py` before schema or production migrations.
