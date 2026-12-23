# Canonical tactical workbench — acceptance contract

Design source: Cyber Daddy agent-display v2.0.0, MIT, original attribution and source revision documented in [UPSTREAM.md](../apps/web/src/display/UPSTREAM.md). No later proprietary design or external fonts/assets.

The default web entry and the official Codex paired workbench launch target (/workspace/display, optionally with the verified project ID) are the actual upstream tactical surface. Explicit Chat navigation remains /chat and opens the global chief-of-staff. Existing Kernel pages are native command-deck destinations of that surface, sharing Spider pink frame / dark panel, OPS paper or OPS dark palette, original font stacks, button treatments and motion. They reuse the actual authenticated React controls; there is no additional API or authorization. No database migrations or service changes.

| Original element | Actual behavior in Kernel mode |
| --- | --- |
| Spider logo / OPS title | Open real cross-project directory |
| Spider top goal / OPS TASKS, WORKFLOWS | Current project's brief and formal work orders |
| OPS AGENTS / agent section title | Existing team/responsibilities workbench |
| Spider flywheel, PROOF; OPS OUTPUTS/MATCHED | Real delivery, artifacts, evidence and review receipts; unknown costs or quality scores stay unknown |
| OPS PENDING | Existing decisions (original permission/owner gates) |
| Spider rules | Existing read-only permission inspection; authorization via original project controls |
| Task feed / executed-code sections | Real project brief and task/event history; no invented execution code |
| Agent seats/cards, task rows, event rows | Verified record dialog; active engineering order opens exact current-round focus only after valid directory token and server revalidation; ordinary task opens original project task detail. The project manager link is shown only for a unique explicit current-round engineering manager, using the original role focus verifier. Ordinary projects or ambiguous/absent roles are labeled unverified, with a project contact check link rather than global chat. Full project, decisions and delivery remain available. |
| Theme picker and OPS day/night | Original theme control, synchronized with parent workbench. DEMO theme changes do not alter live project theme. |
| Pause, speed, full screen | Original visual controls only, not agent control; UI explicitly states animation does not pause project. |
| Particle solver canvas, ADVECT / PROJECT / RERUN | Original explicitly labeled visual experiment, not work order dispatch or model execution. |
| Unmeasured price, quality score and decorative flywheel | Visibly unavailable/unknown or decorative; no fabricated backend data. |
| Parent nav / real project selector | Direct real routes, current project preserved; no automatic mutations. |

The original iframe remains opaque, sandboxed and read-only. ceo-warroom-route sends only a finite route name. The parent accepts it solely from its own frame, on an exact two-field schema, and only scopes to the verified selected project. A stale/denied frame disables project-specific section links. Existing ceo-display-select checks fresh verified IDs, then opens parent-owned actual details. Mutations are still handled by existing React pages and verified by the unchanged backend, including Windows Hello and owner gates. The frame receives no new private data.

Direct /briefing, /decisions, /delivery, /chat, /workspace/* and project-directory entries all render the same canonical parent shell and persist theme while navigating; the auxiliary pixel office remains an explicit route, recolored to the selected theme. Mobile uses responsive parent navigation and accessible list instead of pretending the upstream 1920×1080 scene is a native phone UI. Original desktop animation and reduced-motion behavior are retained. A real Android phone is a separate acceptance step.

Verification:
- cd apps/web && pnpm build && pnpm test
- cd apps/web && pnpm exec playwright test -c display.playwright.config.ts
- Build with VITE_KERNEL_BUILD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, then from repository root run CEO_DISPLAY_BROWSER_TEST=1 python -m pytest -q tests/addendum/test_display_live_browser.py tests/addendum/test_display_board_browser.py (isolated temporary databases and local HTTP only).
