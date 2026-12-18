# Coneale owner setup

- Review the exact release and approve the Oracle maintenance request in the existing private Telegram chat while it is pending. See [Production acceptance](PRODUCTION_ACCEPTANCE.md).
- Use the current legacy MCP URL for account-specific OAuth and discovery testing. See [ChatGPT connector setup](CHATGPT_CONNECTOR_SETUP.md).
- Confirm Cloudflare Workers Custom Domains and Pages access under the account that owns the domain. Keep the public hostname on its current binding until the standalone site passes preview. See [Cloudflare setup](CLOUDFLARE_SETUP.md) and [Domain migration](DOMAIN_MIGRATION.md).
- Request the ChatGPT data export if desired and keep it private pending a verified importer. See [Memory import](MEMORY_IMPORT.md).
- Use the existing permanent installers only for a device you want to enroll permanently. See [Temporary node setup](TEMPORARY_NODE_SETUP.md).
- Review the available browser control paths and the extension's local behavior. See [Browser control setup](BROWSER_CONTROL_SETUP.md).
- Use a write-scoped client and an owner-only destination for messaging acceptance. See [Beeper setup](BEEPER_SETUP.md).

[Recovery and rollback](RECOVERY_AND_ROLLBACK.md) covers Git, Oracle and DNS rollback entry points. [Sprint status](docs/sprint-5-status.md) records outstanding work.
