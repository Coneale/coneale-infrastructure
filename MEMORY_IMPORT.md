# ChatGPT history export and private import

In [ChatGPT](https://chatgpt.com/), open the account that owns the conversations. Choose **Settings → Data controls → Export data → Export** and confirm. Download using the link sent to the verified account. Eligible consumer accounts can also use the [OpenAI Privacy Portal](https://privacy.openai.com/). For organization-managed data, use the workspace's authorized export process. [OpenAI export instructions](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data).

The private Coneale ZIP importer is pending. Keep the untouched export in private encrypted storage and prepare a separate synthetic export for acceptance. Coneale's current checkpoint and context tools handle owner-selected records that clients explicitly send. Archive ingestion and source reconciliation require their own acceptance.

## Private worker preflight

On an authorized worker, install the preflight dependencies into an isolated environment with `python3 -m pip install -r tools/chatgpt_export/requirements.txt`. Run `python3 tools/chatgpt_export/preflight.py --source /path/to/export.zip`. This prints the ZIP SHA-256 and aggregate conversation, branch and duplicate counts. No conversations or files are extracted, transferred or indexed by preflight. Larger archives can use `--max-expanded-gib` with an explicit limit up to 256. The current common export layout is described in [research using native ChatGPT exports](https://spirals.stanford.edu/assets/pdf/moore_characterizing_2026.pdf#page=14).

## AwareSpan boundary

The AwareSpan model registry is designed to track reviewed model artifacts and reproducibility metadata. Use a dedicated Coneale project namespace for any future owner-approved AwareSpan memory linkage. Keep the personal archive and its searchable derivatives away from model releases, training datasets, incident dashboards and collaborator data. Project linking and owner-only retrieval still need implementation and acceptance.
