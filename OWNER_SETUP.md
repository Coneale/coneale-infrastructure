# Coneale owner setup

- For a future Oracle release, review the exact SHA and approve its pending maintenance request in the existing private Telegram chat. The recorded Sprint 5 requests completed. See [Production acceptance](PRODUCTION_ACCEPTANCE.md).
- Use the current legacy MCP URL for account-specific OAuth and discovery testing. See [ChatGPT connector setup](CHATGPT_CONNECTOR_SETUP.md).
- Confirm Cloudflare Workers Scripts Edit access under the account that owns the domain. `coneale.bchbenjamin.in` is already attached to the `coneale-admin` Worker; deploy its Static Assets binding to publish `apps/coneale-showcase`. Pages access is not needed. Keep the existing custom-domain and `/pi/auth/*` callback binding intact. See [Cloudflare setup](CLOUDFLARE_SETUP.md) and [Domain migration](DOMAIN_MIGRATION.md).
- `ai.bchbenjamin.in` still has a proxied CNAME to `ai-agent-qgm1.onrender.com`, but the Render origin currently returns `404` / `x-render-routing: no-server` and the service is absent from the connected Render workspace. Do not switch the CNAME to DNS-only or cut over to an empty replacement. Restore a real, data-preserving Gateway origin and verify health/authentication before changing DNS.
- Request the ChatGPT data export if desired and keep it private pending a verified importer. See [Memory import](MEMORY_IMPORT.md).
- Use the existing permanent installers only for a device you want to enroll permanently. See [Temporary node setup](TEMPORARY_NODE_SETUP.md).
- Review the available browser control paths and the extension's local behavior. See [Browser control setup](BROWSER_CONTROL_SETUP.md).
- In the existing [Coneale integrations console](https://relay-gcp.bchbenjamin.in/pi/auth/connections), use **Connect Monid** for the provider OAuth approval or **Discover / Enter key** to enter an authorized Instabox provider secret in the password field. Test scoped tool discovery after either setup. Keep Instabox MCP separate from the Instabox worker.
- Use a write-scoped client and an owner-only destination for messaging acceptance. See [Beeper setup](BEEPER_SETUP.md).
- To enable owner-approved privileged remote SSH operations (`remote_ssh_admin`, e.g. AWARESPAN disk inspection from `pi5`), update the worker helper via `provision-worker-admin.py` and configure `/etc/personal-ai/remote-ssh-targets.json` (`0600 root:root`). See [Worker administration](docs/deployment/worker-administration.md).

[Recovery and rollback](RECOVERY_AND_ROLLBACK.md) covers Git, Oracle and DNS rollback entry points. [Sprint status](docs/sprint-5-status.md) records outstanding work.
