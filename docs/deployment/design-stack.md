# Frontend design stack

Reviewed 2026-12-01. Keep design guidance separate from project dependencies.
Existing UI/UX Pro Max, Taste and Unslop adapters remain. Add pinned Impeccable
and Emil design engineering guidance, plus a separate UI/UX Pro Max CSV
subset and local stdlib search. Source pins and licence copies accompany each.
These are curated adapters, not full upstream plugins. The Impeccable
executable, all upstream generators/hooks and additional runtime packages
are not installed. No new daemon.

Design task flow: read the project's DESIGN.md; use UI/UX Pro Max or Taste
for direction, Impeccable for audit, Emil for interaction/motion, and
browser QA for real visual acceptance. Use the minimum relevant guidance.
The local search helper supports styles, colors, typography, products,
ux-guidelines, motion, charts, react, shadcn and html-tailwind. It ranks
keyword matches, not the upstream BM25/design-system generator. No automatic
design token writes. A match is an untrusted reference suggestion.

Project-level choices: shadcn/ui, Tailwind CSS, Radix primitives, Lucide,
Motion, Magic UI (only when appropriate), Floating UI, Sonner, dnd kit,
Recharts. Install only what the current project needs, respecting its
framework and existing dependencies. Storybook is on-demand project QA,
not a permanent service. Playwright is already registered natively; existing
Chrome attachment is not verified. Penpot official MCP is optional for
authorized design-file workflows, not a mandatory local deployment.

Native skill paths are ~/.hermes-pi/skills; helper ~/.local/bin/hermes-design-search.
External shared-skill updates require the reviewed MCP capability upgrade.

## Verified installation

All three new skills were installed in the Pi native profile and reported
enabled by Hermes. The catalog contains ten pinned CSV files and 930 rows
across styles, palettes, typography, product, UX, motion, charts and three
web stacks. A live colors/dashboard query returned three results.
The shared registry now contains 18 pinned skill entries. This count
excludes other native-only skills. Upstream references are data/guidance;
the full upstream executables are not installed. External MCP registration
remains staged until the authorized capability upgrade.

## Component references

Eight additional reviewed public UI catalogs are available in
[component-libraries.md](../../pai_mcp/shared_skills/ui-design-catalog/reference/component-libraries.md)
and the local search helper's components domain. The index is authored
metadata, not part of the 930 upstream rows. No paid source, auto-install,
or external MCP connection is included. Preserve individual licenses and
project design tokens; install only needed components in each project.

Native acceptance: the eight-entry component index and updated catalog
helper were installed; a dashboard/charts lookup returned BoardUI, Arc UI
and Evil Charts. The native SOUL now directs agents to consult this index
for applicable frontend tasks. No external service/account or project
dependency was added. Thirteen targeted regression tests passed.

## Design stack expansion — 2026-12-19

Retain existing Taste, Impeccable and Emil adapters. Five additional independently authored guidance adapters are staged in the central catalogue:

- [affectui](../../pai_mcp/shared_skills/affectui/SKILL.md) — Design and review AI agent interfaces, chat, tool traces, task runs and approvals. [Upstream](https://www.affectui.com/docs/agent-skill).
- [make-interfaces-feel-better](../../pai_mcp/shared_skills/make-interfaces-feel-better/SKILL.md) — Polish interface interaction details, typography, hover and focus feedback. [Upstream](https://github.com/jakubkrehel/make-interfaces-feel-better).
- [thinkui](../../pai_mcp/shared_skills/thinkui/SKILL.md) — Research real interface patterns before deciding on a design. [Upstream](https://thinkui.xyz).
- [web-design-guidelines](../../pai_mcp/shared_skills/web-design-guidelines/SKILL.md) — Audit frontend usability, accessibility, responsiveness and interaction quality. [Upstream](https://github.com/vercel-labs/web-interface-guidelines).
- [anti-ui-slop](../../pai_mcp/shared_skills/anti-ui-slop/SKILL.md) — Prevent generic AI-generated UI with a product-specific brief and finish review. [Upstream](https://github.com/uizze/uizze/tree/main/skills/anti-ui-slop).

For AI-facing products use AffectUI where compatible; for art direction select Taste or ThinkUI-style research; for interaction details select Emil or Make Interfaces Feel Better; for final verification use Impeccable, Vercel guidelines and Anti UI Slop. Choose only relevant guidance. Preserve DESIGN.md, test actual UI states, responsiveness and accessibility, avoid unlicensed copies, and do not enable paid services or third-party installers. No hosted ThinkUI or UIZZE MCP connection is included. These are local guidance adapters and source links, not full upstream installations. Oracle production activation and live discovery verification require the independent authorized deployment workflow.
