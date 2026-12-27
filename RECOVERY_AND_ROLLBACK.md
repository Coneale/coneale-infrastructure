# Recovery and rollback

Oracle deployments use the reviewed `owner_maintenance` action and Telegram approval. The Oracle updater backs up files and service configuration under `/var/backups/hermes-owner-controls.*` and automatically restores them when its validation fails. Inspect the terminal maintenance result for the backup directory. Keep the reviewed previous SHA available if a later behavior regression requires another independently approved rollout. [Operations runbook](docs/operational-runbook.md) · [Database recovery](docs/recovery/backup-restore-guide.md).

Preserve the legacy MCP host throughout domain migration. If a new binding fails, remove only the new association and restore the captured DNS and Worker binding for that hostname. Re-run metadata and invocation checks on the legacy URL.

Archived local job output is in `.artifacts/sprint-5-archived-jobs/` under the projects root. Its three directories can be moved back individually. Git worktrees and local edits were preserved.
