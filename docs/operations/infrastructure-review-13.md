# Infrastructure Review 13 — verified implementation ledger

28 December 2026. Branch: feat/infrastructure-review-13. **Not deployed.**

The canonical checkout remains rescue/pi-preservation-20261227 at46fb727, untouched.
Origin is Coneale/coneale-infrastructure; reviewed main base3ef787a. The existing
review worktree, ca92dfe browser commit and uncommitted shared-context changes were
preserved and extended. Related browser PR79 remains open; no duplicate cherry-pick.
No AWARESPAN/decommissioned GCP access or production device/service mutation occurred.

## Changes and boundaries

- Generic binary transfer uses existing authenticated tasks/worker helper,4KiB chunks,
  128MiB files,1h TTL,4/client-node and16/worker sessions, durable state, checksums,
  no-follow paths, no overwrite and final-ack recovery. Beeper patterns were reviewed;
  no Beeper dependency was added. See ../deployment/file-transfer.md.
- Node revoke/remove are distinct, audited and protected in backend. Removal atomically
  deletes current registry/metrics/browser metadata; preserves task/audit history and
  disabled schedules. Active tasks block removal. Pi5, primary/control-plane and
  explicitly pinned/essential nodes are protected. No device is shut down or erased.
- SSH-only registration references validated existing target configuration: discovery,
  edit/policy/client grants, disable, bounded connectivity probe and confirmed removal.
  It never enrolls a worker or expands the existing privilege/approval ceiling.
- Browser profile locks retained; current compositor enumeration and exact-window
  refusal added. Native focus is rechecked before each planned input. Real Chrome
  fixture exposed a paste backend returning dispatch with no inserted text. wtype
  now types without changing clipboard; fallback requires consumption confirmation.
- Owner-shared defaults cover API/store/workflows; explicit private and legacy private
  data remain protected. Terminal results remind callers to publish a compact handoff.
  Shared/native continuity skills and reviewed installer inputs are synchronized.
  MCP cannot observe private reasoning or inject memory into open conversations.

## Actual acceptance

Isolated authenticated HTTP test creates real fixture client/node credentials,
submits and claims tasks, executes the real transfer controller subprocess, reports
results and downloads the bytes. Final hashes match. This is not deployed acceptance.

A separate headed Chrome fixture verified actual window enumeration, exact full-title
focus, Unicode typing, Tab/Enter button activation, DOM result and nonexistent-window
refusal. The screenshot was visually inspected. Only fixture browser/profile closed;
no owner account, clipboard content, personal tabs or unsaved work touched. Actual
Chrome form/viewport fixtures cover390/768/1280px and reduced motion. Screenshots:
/tmp/coneale-review13-evidence/graphical-fixture.jpg and ssh-owner-{390,768,1280}.png.
These are local source-rendering fixtures, not authenticated production-console tests.

Tests cover binary integrity/resume/expiry/corruption/quotas/paths/client-node binding,
HTTP scope enforcement, node safeguards, SSH privilege/placement isolation and shared
context publishing/retrieval/private opt-in. Final counts and CI IDs are in the PR.

## Branch/worktree cleanup

All branches/worktrees inventoried. Recovery/dirty/unique/open-PR work preserved.
The following were ancestors of main, had merged PRs, and no deployment branch refs:

| Removed | Preserved commit | Evidence |
|---|---|---|
|local+remote fix/oracle-extension-swap-namespace|e13439efd3227a86ba27391063937f9acc6d944a|PR78 merged|
|.worktrees/coneale-oracle-capacity-20261223|same|Clean including ignored files; no active process cwd|
|local+remote fix/ssh-execution-guidance|38e8271cea1d38bf85a26444ae817d98c7506ea6|PR4 merged; no worktree|

Per-branch checked SHA leases were used. One incorrect deletion lease was rejected;
it was corrected to the recorded actual tip. No concurrent remote work overwritten,
no bulk pruning; commits remain reachable from main.

## Installation and outstanding acceptance

1. Review/merge PR, then obtain existing independent production/native-profile approval.
   No deployment request was submitted by this review.
2. Back up the existing DB; access_revoked is additive. SSH metadata is separate from
   enrolled nodes in that protected DB. No automatic registry deletions/migrations.
3. Install approved worker release plus owner-local install-file-transfer.sh. A control-
   plane release alone does not install a helper in worker homes. Verify allowed roots.
4. Validate actual SSH executor registry/key access without weakening permissions.
   Fixture probes do not establish live device connectivity.
5. Refresh actual external schema after deployment. Current connected tool inventory
   lacks workflow read/write, file_transfer and ssh_node_action. No permission evasion.
6. Selective milestone writes use remember_context; legacy connector cannot update
   the stable workflow checkpoint. Report that limitation and retain this Git ledger;
   do not claim a failed/unavailable write succeeded.
7. Physical expired transfer files are reclaimed on next request, not by a daemon.
   Stage storage using the documented bounded transfer budget.

## Final local verification

- Exact implementation commit86136eb: complete Python suite486 passed,6 skipped;
  affected transfer/API runtime suite17 passed after the final scope correction.
- Auth/frontend unit suite:80 passed; edge suite:8 passed.
- Actual headed fixture and rendered SSH forms described above passed; screenshots
  inspected at390/1280px. The textarea sizing defect found in screenshots was fixed.
- New Python modules pass targeted Ruff F/E9 and Ruff formatting checks. Compileall,
  affected shell syntax and Node syntax pass. No separate typechecker/build target
  exists for these Python/vanilla-JS components; native services were not rebuilt.
- Artifacts are local, sanitized fixtures only. No production acceptance is inferred.


PR: https://github.com/Coneale/coneale-infrastructure/pull/81. Implementation commit
86136eb0b45ba7441ff757850e802ea90072c665 passed CI52326303825 (all four jobs) and
secret scan52326303786. The follow-up adds the already locally verified responsive
browser fixture to the existing CI job. Shared handoff document:doc_6cf13d5607be975b;
selective milestone indexed and owner_shared. Stable workflow-write tool is absent
from the current connector; no successful checkpoint mutation is claimed.
