# Sprint 5 worktree audit

Baseline `e7a3753e232d45edf0e27243ab0b6a29611c2144`; Phase 0 verified on `main` (`92b17b958ad425130f880417ead98e2ebd99910c`), active branch `sprint5/mcp-reliability` in `/home/bchbenjamin/projects/coneale-sprint5`.

Dirty worktrees re-verified on 2026-12-18: `personal-ai-infrastructure` (`rollback-selinux-policy.sh`, preserved), `coneale-beeper-handoff.YqwrYC` (5 files + `PROGRESS.md`, recovered/superseded by `main`), `coneale-context-budget` (`control-plane/storage.py`, already merged), `coneale-ui-handoff.6rZdMM` (`tests/unit/test_context_budget.py`, recovered), plus untracked artifact worktrees (`coneale-admin-ops`, `hermes-owner-permissions`, `coneale-login-motion`, `coneale-native-admin-acceptance`). All preserved untouched.

| Worktree | Disposition | Review |
|---|---|---|
| coneale-beeper-handoff.YqwrYC | RECOVERED | Ported CLI timeout and interruption mapping, encoded attachment length validation, and bounded partial-result reporting and deduplication in the active REST search path. |
| coneale-beeper-handoff.YqwrYC | SUPERSEDED | Main already replaced slow chat search with paged Desktop API reads and supports both cursor formats. The draft's CLI fallback discovers a generic `--cursor` flag and does not match the active REST pagination contract. |
| coneale-context-budget | ALREADY_MERGED | Main has literal term matching, weighted title/body matches, an added project score, a six-result cap, 600-character snippets and deterministic ordering. The older unscoped workflow implementation is superseded by revision-checked shared and private workflows. |
| coneale-ui-handoff.6rZdMM | RECOVERED | Ported strict result-cap, smaller-page ordering and snippet-only assertions. Git recognized the committed dashboard patch upstream. |
| coneale-admin-ops | GENERATED_ARTIFACT | Untracked installer fragments. Preserved in the original directory. |
| hermes-owner-permissions | GENERATED_ARTIFACT | Untracked test toolchain. Preserved in the original directory. |
| coneale-login-motion | ALREADY_MERGED / GENERATED_ARTIFACT | Git recognized the login patch upstream. Local package tree remains in place. |
| coneale-native-admin-acceptance | GENERATED_ARTIFACT | Untracked native admin install fragments. Preserved in the original directory. |
| personal-ai-infrastructure | OWNER_MODIFICATION_PRESERVED | Local rollback change extends SELinux port rollback from Enforcing to Permissive. Existing ingress patch has a Git-equivalent upstream patch. Keep the local edit pending separate validation under both SELinux modes. |
| Former tracking branches | SUPERSEDED / ALREADY_MERGED | The prior topology document describes the December 4 rollout and has since been updated with newer evidence. Its FastAPI pin is present on main. The unmatched Telegram commits are contained in the squash for PR #21 (`10f8d6c`), including callback binding, concurrent resolution, durable writes and nested credential rejection. Preserve the historic refs. |

PR #27 remains relevant where the Pi and Oracle databases still diverge. Compare against current databases using sanitized counts and dry-run reconciliation before considering its migration utility. PR #1 is open and carries a bounded launcher whose current authorization and lifecycle need review. PR #27's isolated merge `40b8ea9` is outside canonical main and its merge tool is absent there. PR #1 includes legacy launcher experiments requiring a current authorization and product review before reuse. Both PRs remain open.

Moved the three inactive top-level Coneale job-output folders under `.artifacts/sprint-5-archived-jobs/` for reversible cleanup. Preserved the worktrees, worktree metadata, installer fragments, package trees and unrelated projects.
