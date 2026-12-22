# Cyber Daddy agent-display

Adapted from https://github.com/cyberdaddyleo/agent-display at v2.0.0 (89362ddbfb89da8d7d0c4f536d42607ce75fc899), under MIT. See LICENSE.upstream (original copyright and license). The original HTML, CSS, themes, canvas and interaction motifs are retained; CEO Agent adds a read-only data bridge, disables simulation in Kernel mode and labels the original simulator DEMO. No external fonts or API/network fetches in the sandboxed frame. The upstream JavaScript is a same-origin static asset (exact URL CSP); no inline script exception is required. Changes are separate from upstream. No later upstream noncommercial version is used.

## Runtime and acceptance

- Open the existing workbench navigation entry or /workspace/display?project=<project-id>.
- Kernel mode (default) reads existing project, responsibility, work order, attempt, decision, artifact and event records. The isolated frame receives a narrowly projected record DTO, not host identities, private provider sessions, or raw event payloads.
- A claimant-matched host receipt plus unexpired lease, verified at the snapshot observation time, is not a guarantee of a currently responding external model. The UI labels a bare lease as a claimed lease; only a uniquely bound, current engineering board order distinguishes CLAIMED (awaiting start) from RUNNING (formal work-order state), not proof of model work, rather than inventing live tokens, cost, throughput, quality score or hidden work. The original room art and ring remain decorative. Actual parent-child links, recorded counts, and new distinct task events drive the visual state.
- Disconnect or denied reads clear data, never seed simulated entries. Original DEMO is explicit and watermarked; particle solver is independently marked DEMO. Animation controls only affect painting, never pause a project or authorize an operation.
- Details open original persisted task/role/event records. Authority-changing operations remain in the existing workbench/decisions route; this integration introduces no mutation endpoint or new access grant.

### Test commands (Windows)

From apps/web with frozen project dependencies and Chromium installed:

- node node_modules/typescript/bin/tsc -b
- node node_modules/vitest/vitest.mjs run src/display/snapshot.test.ts src/office/Office.test.tsx --maxWorkers=1
- node node_modules/@playwright/test/cli.js test -c display.playwright.config.ts
- For real isolated Kernel HTTP and built UI acceptance, set PowerShell $env:VITE_KERNEL_BUILD=('a'*40) and run node node_modules/vite/bin/vite.js build from apps/web. Then from repo root set $env:CEO_DISPLAY_BROWSER_TEST='1' and run python -m pytest -q tests/addendum/test_display_live_browser.py. The test uses an independent temporary database, a reserved loopback port, and real claim APIs; never the deployed Kernel.
- Backend regression: python -m pytest -q tests/addendum/test_local_workbench.py tests/addendum/test_role_workbench.py.

No native host provider execution, real user database, Windows owner consent, or production deployment is included in this acceptance.
