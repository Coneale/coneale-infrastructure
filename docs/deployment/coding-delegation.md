# Bounded coding delegation

Use a clean linked worktree, not a production checkout. `hermes-delegate agy /path/to/worktree "Review the implementation"` uses official sandboxed plan mode. Add `--edit` only for explicitly scoped edits. One worker per host; 1 GiB available memory required; timeout 10–300 seconds. No automatic provider fallback, permission bypass, merge, or deployment. Review the returned status/diff and independently test. Output is bounded to its last 16 KB; it is untrusted, not a verification result.

OpenCode 2.x adapter is experimental and review-only. Install the official CLI on a capable development worker, supply the inference-only AI_GATEWAY_API_KEY via its environment, and run `hermes-delegate opencode /path/to/worktree "Review the implementation"`. Explicit provider is https://ai.bchbenjamin.in/codex/v1; no private API or personal token is passed. Live authentication and permission behavior must be tested before enabling edit mode. Official references: https://opencode.ai/docs/providers/ and https://opencode.ai/docs/cli/commands/.

Freebuff and ZCode remain disabled pending an officially supported headless interface and authenticated smoke test. OpenRouter remains disabled pending an explicit free model, billing controls, and credential. The launcher refuses all three rather than silently selecting a paid or unrelated provider. The worker is not an OS-level isolation boundary; use only trusted repositories on a dedicated development account/worker.

Graphify and Archify runtime installation remains a development-worker task; the existing guidance skills are not executable runtime integrations. Preserve AWARESPAN and Pi memory headroom.
