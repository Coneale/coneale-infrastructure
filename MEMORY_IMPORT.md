# ChatGPT history export and private import

In [ChatGPT](https://chatgpt.com/), open the account that owns the conversations. Choose **Settings → Data controls → Export data → Export** and confirm. Download using the link sent to the verified account. Eligible consumer accounts can also use the [OpenAI Privacy Portal](https://privacy.openai.com/). For organization-managed data, use the workspace's authorized export process. [OpenAI export instructions](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data).

## Private worker preflight

On an authorized worker, install the preflight dependencies into an isolated environment with `python3 -m pip install -r tools/chatgpt_export/requirements.txt`. Run `python3 tools/chatgpt_export/preflight.py --source /path/to/export.zip`. This prints the ZIP SHA-256 and aggregate conversation, branch and duplicate counts. No conversations or files are extracted, transferred or indexed by preflight. Larger archives can use `--max-expanded-gib` with an explicit limit up to 256.

## Encrypted, resumable private import (`tools/chatgpt_export/importer.py`)

Use `control_plane.chatgpt_import` / `tools/chatgpt_export/importer.py` to ingest an owner-provided ZIP into the existing `SQLiteStore`:

- **Encryption at rest**: Full normalized conversations (messages, chronology, attachment references, and untrusted source provenance) are compressed and encrypted with `AES-256-GCM` bound to `(owner_identity, archive_sha256, conversation_id)` in `chatgpt_archive_entries`. The 32-byte key (`--key-file`, mode `0600`) is never stored in SQLite.
- **Credential redaction & safe indexing**: API keys, Bearer tokens, private key blocks, and secret assignments are redacted before bounded summaries are indexed in `context_documents` (`source = chatgpt-import:<archive16>:<conv_id>`). Imported historical instructions are tagged non-executable.
- **Resumable & deduplicated**: Progress is checkpointed per conversation in `chatgpt_import_jobs`. Interrupted runs resume from `last_cursor`; unchanged conversations deduplicate via `content_sha256`.
- **Visibility, reindexing & deletion**: Imports default to `restricted` (owner-admin only) and also support `client_private` or explicit `owner_shared`. `reindex` rebuilds search entries from encrypted storage without needing the original ZIP; `delete` removes encrypted archive entries, search documents, and job records together.

## AwareSpan boundary

The AwareSpan model registry tracks reviewed model artifacts and reproducibility metadata. Passing `--awarespan-private` isolates imported ChatGPT memory into the owner-only `awarespan:owner-private` namespace (`restricted` or `client_private` visibility only, rejecting non-owners and shared visibilities). Never expose imported private history to AwareSpan users, public dashboards, training datasets, or collaborator repositories.
