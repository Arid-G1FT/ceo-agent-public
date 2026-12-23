# Local Windows release

Run from a clean checkout at the exact release commit. The release uses the same ASGI process for the existing local helper port (8000) and workbench port (7100), both IPv4 loopback. It does not mount these routes in the cloud dashboard. Do not start the Vite development pair in parallel.

## First local instance (no previous project)

Use this only for a genuinely new local project. For an existing project, retain its UUID, database, evidence and approval history. Use the migration or recovery instructions below; do not register it a second time. No sample roles, receipts or work orders are imported on first use.

Install only the Python and frontend dependencies from the repository README in a clean checkout. Do not start its development servers. Use a trusted, local NTFS parent directory controlled by the machine owner. The new directory must not exist and must be outside the checkout. From the release root in a fresh PowerShell session:

```powershell
$build = (git rev-parse HEAD).Trim()
$env:VITE_KERNEL_BUILD = $build
npm --prefix apps/web run build
if ($LASTEXITCODE) { throw "Workbench build failed" }
$dir = Join-Path $env:LOCALAPPDATA ("CEOAgent-Alpha-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$goal = Read-Host "First project's real, non-secret goal"
$first = .\.venv\Scripts\python.exe -m scripts.local_kernel init --directory "$dir" --goal "$goal" --build $build
if ($LASTEXITCODE) { throw "Initial registration failed; do not reuse an existing directory" }
$r = $first | ConvertFrom-Json
$env:CEO_AGENT_ARTIFACTS = Join-Path $dir "artifacts"
$env:CEO_AGENT_BACKUPS = Join-Path $dir "backups"
$env:CEO_AGENT_WORKSPACES = Join-Path $dir "workspaces"
$env:CEO_AGENT_LEDGER = Join-Path $dir "ledger.json"
.\.venv\Scripts\python.exe -m scripts.local_kernel serve --db $r.database --project $r.project --instance $r.instance --build $build
```

Open `http://127.0.0.1:7100/` and select the registered project. The project starts in **SCOPING**, with no execution rights. Do not run the development pair on the same ports. Initialization neither enrolls the owner nor verifies an executor; use the genuine, separately verified native controls below for real file work. A missing control, owner verification, or real seat is a blocker, not an invitation to use example identities. Preserve the IDs and database together. If interrupted, inspect the directory: never remove an earlier instance or overwrite evidence to retry. The database and its directory are published together in one no-replace rename: if the destination already exists when the rename runs, initialization fails without changing it. Use local NTFS on Windows; Linux requires filesystem support for `renameat2(RENAME_NOREPLACE)`. There is no fallback that writes into an occupied directory. Use a trusted parent not subject to renaming or redirection; this is a publication guarantee, not protection against later changes by a process already authorized to edit that directory.

## Migrate an existing registration (not first use)

1. Run the Windows PR checks. Set `VITE_KERNEL_BUILD` to the full release SHA and run the locked web build in `apps/web`. The production browser compares that SHA, the page's instance marker and the JSON readiness response before mounting.
2. Stop new submissions, settle in-flight work, capture the active build and launch settings, and make a consistent SQLite backup plus matching workspace, artifact and ledger backups. Verify a restore into a new directory before switching. Keep the old instance and the standalone registration read-only after cutover.
3. Use `python -m scripts.local_kernel stage --base PREVIOUS.db --registration REGISTRATION.db --output NEW.db --project UUID`. This one-time command reads only from both inputs, copies the previous database, imports one untouched native registration and assigns no grants. It validates a private copy before publishing the new file. An existing output or SQLite sidecar is never overwritten. If validation fails, correct the inputs and retry the same unused output path. Keep the returned instance id. Never point the new service directly at the old standalone engineering directory.
4. Set the local workspace, artifact, backup and ledger directories to their intended release paths. Run `python -m scripts.local_kernel serve --db NEW.db --project UUID --instance INSTANCE --build SHA`. Verify both ports with `python -m scripts.local_kernel probe --project UUID --instance INSTANCE --build SHA`. A wrong or occupied port must fail startup. Verify the same project via MCP and the real workbench, including stream reconnection, actions, and visible build. Registration and scoping alone must never issue work.
5. If checks fail, stop accepting work and preserve the failed store, files and all receipts. Reconcile any newly committed activity before switching back to the previous binary and matching storage. Do not run an older release against a newer engineering store. Never overwrite the newer database or replay a submitted action to recover its receipt.

A browser launch does not authorize planning or implementation. The tests use synthetic roles and are not real production acceptance. Automated results are 未经人工抽验.

## Reviewed engineering orders

Build the Windows consent program from the same clean release with `pwsh -NoProfile -File scripts/build_consent.ps1` using Desktop C++ Build Tools and the Windows SDK. Retain the returned SHA-256 in the protected launch configuration. Check availability with `build\owner_consent.exe --check` under the database owner's interactive account. Supply the retained hash as `--consent-sha256` to `serve`. A missing pin or unavailable Windows Hello blocks new confirmations. Never recompute the trusted pin from whichever file happens to be installed when serving.

The no-prompt check reports `available:window` for the desktop interop interface. Only an absent interface (`E_NOINTERFACE`) selects `available:system`, which uses the same Windows Hello verifier without an owner HWND. This checks interface selection only. Confirm the actual prompt on the deployment machine. A cancellation, error, timeout or mismatched response ends that request. Never retry automatically through another interface.

The registration and offline planning stages can run without a grant. The coordinator records a baseline and selects whether experts are needed. A separate registered reviewer checks the original proposal. File work requires a Codex charter with explicit offline roots and tested native file, tool and network restrictions. The operator must verify actual control reports for this exact declaration, build and expiry. A session mapping, an agent promise and an ordinary successful file write are insufficient. Never present synthetic fixtures as those reports.

The local workbench shows the reviewed plan, effective capabilities, roots, responsible people, limits and expiry. Open the Windows confirmation from that page only. Compare the project, version, digest and full requested action in the native window. An unexpected prompt must be dismissed. Only a successful Windows Hello verification for this request can commit the receipt and dependency-bound tasks. The Kernel checks the database owner, instance, release and the current reviewed scope again after the prompt. Returning the proposal requests a rewrite without activating it. A post-dispatch rework keeps the original receipt and the order history. Independently reviewed wording changes and reductions within the existing assignment require no new confirmation. A new root or tool inside the frozen contract requires an incremental receipt. New assignees, network access and budget increases cannot be added via this revision path.

An approved project shows its approved scope, approval receipt and expiry in **实施授权**. To stop the current project workflow, enter a reason and select **撤销实施授权**. Compare the separately displayed withdrawal digest and project with the Windows Hello prompt. The Kernel rechecks the exact active approval after verification. The workbench retains read-only order progress and conceals private communication. The workflow stays stopped and preserves orders, prior approvals and delivery evidence. Completed projects remain read-only for implementation authority. A replay of the same approval or withdrawal returns its recorded result.

An iteration opened by the already-bound root on its private planning stream shows **本轮仅规划** until implementation is approved. Independent review makes that round's scope available for the usual single Windows Hello confirmation of implementation. The original round remains historical.

For an open TEST objection in this private iteration, the bound root may record the actual experiment through `observe`. Its `answer` contains the objection ID, offered material IDs in `evidence`, and a factual `summary` with the conditions, result and limitations. Replacing a record requires its current version in `supersedes`. The reviewer sees each pending observation. This step grants no authority and records no owner verification.

On the reviewed proposal, check each experiment against the original and check the proposed scope. Confirm both in the same Windows dialog only if they match. Return the proposal if corrections are required. A missing acknowledgment, changed record or canceled prompt leaves dispatch blocked. FACT, CEO decisions and later changes retain their separate checks. Always run acceptance again on the delivered software.

This assumes a trusted Windows account, release directory and service. Do not grant workers access to the account, backend files, owner process or database. Disable new work before changing releases. Recheck any active proofs and reconcile open orders before upgrading. Static reviews and automated test results are 未经人工抽验.

## Role actions and status

- A fresh local owner verification for a role handover, objection or implementation decision also verifies the initiating window for project communication. The prompt describes this effect. Sign-in, reads, receipt replays and ordinary messages cannot open or extend a session. A verified window can ask, answer, acknowledge, close the owner's questions, remind an assignee or request rework on a submitted order. A direct reply records both acknowledgement and answer atomically. Only the question's sender confirms closure. Communication confers no right to claim, sign, execute or approve.
- Sessions live in the service process and bind the origin, window, project, round, authority, roster and native client. The window hides private text at expiry and after ending communication. Select **结束本窗口沟通** to end this window early. A new window, reload, replacement client, detected account failure or changed grant requires a fresh identity check. With no usable session, **恢复本人身份** starts Windows Hello for communication only, for up to 30 minutes. A cancelled or mismatched verification does not open communication. Implementation approval and withdrawal still require their own scope checks.
- The current Codex host connection supplies no independently verifiable owner decision bound to the project and scope. The Kernel still requires the installed owner adapter for these decisions. Origin checks and browser fetch metadata reject contradictory requests. A local program can construct HTTP headers, so they never serve as owner proof. Do not accept a prompt you did not initiate.
- A reminder records a request for the assigned person to claim. An actual claim must arrive on that actor's private native workbench channel. A task is dispatched, waiting for a dependency, claimed, started, submitted or independently accepted according to Kernel records. Starting does not complete the task.
- An owner may request rework on the current submitted attempt. The original is retained and cannot pass review while the request is active. A negative independent review allows a new attempt. Returning a proposal instead leaves the project unactivated.
- The addressee must acknowledge and answer. The sender closes the question. Open task questions block delivery and acceptance. No automatic transition treats stored messages as read. Host leases and fencing values are kept out of the role surface.
- Host identity fields on an ordinary HTTP request do not constitute a session. Only an isolated native broker may set the actor context. A running broker and independent operator verification of its control reports are required before production file work.

### Connecting a local native team

For a transferred registration, enable local planning explicitly with `CEO_AGENT_PLANNING=1` on the new process only. Without this switch, the workbench blocks succession before prompting. Launch the verified build from the intended coordinator's desktop session with `--native-sha256` pinned to the installed Codex program. The runtime receives the current desktop thread and CLI location from its launcher. No public route accepts a role, executable, tool callback or reply. An ordinary session mapping is only an association.

Open the workbench from the initiating Codex conversation and compare the displayed launch reference with that conversation. Select **连接本机 Codex** to check the independent Codex login. If sign-in is required, keep the initiating tab open and select **打开官方登录页** there. This deliberate browser navigation uses a single-use handle tied to the launch, project, origin and initiating window. Complete sign-in at `auth.openai.com` within five minutes, then return to the workbench. An expired attempt, a closed workbench or an interrupted callback may require reconnecting. Keep login links, codes and credentials in the official sign-in flow.

The pinned Codex app-server owns the callback and the separate `codex-local/profile` next to the local database. The initiating request alone receives the short-lived form handle. The form redirects to the official site with no referrer. The Kernel checks the matching completion, closes that temporary channel and verifies local sign-in before starting isolated seats. The workbench displays the login source and account or channel problems. Windows Hello remains on consequential role changes and project authority requests. Exclude the entire `codex-local` directory from exports, evidence, version control, diagnostics and database backups. Keep this profile bound to the owner and the official Codex sign-in flow.

When the original sessions cannot continue, review the new desktop coordinator and isolated seats in the Windows prompt. A role change replaces the prior named decision-maker for future triage and proposals only. The original records, restrictions, materials, budget and deadlines stay intact. It opens planning without activating any orders. It cannot be used after work starts. The seats are ephemeral. A channel loss must stop further dispatch. Never reuse a previous seat's identity or imply that the prior decision-maker replied.

Both sign-in and seat processes use `codex-local/temp` for temporary files. Keep this directory local and writable by the interactive owner. The parent environment and the empty seat workspace stay unchanged. Before release, check a fresh app-server handshake outside the test runner as well. The runner supplies its own writable temporary directory and can mask a startup failure.

### Interrupted specialty missions before dispatch

Only a manager on a running mission may propose a split. The native participant returns a text plan within the approved team. Direct delegation and external tools remain prohibited. Only the Kernel dispatches the proposed work after independent acceptance.

If an approved iteration loses its desktop channel before the first accepted split, finish all outstanding questions and verify a restorable backup. Start the reviewed release from the same project and original coordinator. Reconnection requires every text mission to be independently returned or to have one expired, started claim without any submission. A live lease, outstanding call, unresolved review, prior replacement, changed grant, occupied output workspace or dispatched child blocks this procedure. Keep the original records for reconciliation.

Connect in the workbench. Compare the project, launch reference, build, original approval, proposed roles, orders, controls and digest with the native Windows dialog. Confirm the changed identities only if they match. A canceled or stale confirmation leaves the old orders untouched. A successful confirmation fences the expired claims without creating findings or delivery evidence. The replacement managers must personally reclaim the original orders. Previous private questions remain archived. Reconfirm any unresolved interface details with the current roles. No implementation, budget or file permissions are added. During a later supervised restart, the already retired claims remain closed.

### Private coordination

Use `python -B -u -m scripts.local_kernel desktop` with a fresh `--service-log PATH`, the same verified release arguments as `serve` and the pinned native adapter. This launch is for the initiating desktop agent. The machine owner uses the workbench. The launcher keeps private input and output pipes to the service. Closing them disables further coordination while the workbench can keep serving read-only status.

The launcher and same-user Windows environment are trusted. A thread identifier and a pipe alone cannot authenticate the desktop conversation. Use `binding` on the original channel and compare its public launch reference in that conversation and in the Windows verification window before consenting. Reject a mismatch. The root sends one JSON operation on the original channel. `next` returns its current scoped packet or runs the next assigned native seat after reserving its allowance. `reply` accepts only the root's ticket and answer. `board` and `message` operate as the coordinator. A missing completion requires checking the outstanding reservation before continuing. A terminal failure is charged, and unavailable usage consumes the whole reservation. No action accepts a substitute actor, a callback from the browser or an owner receipt.

For transferred sessions opting into ENUM_V1, the only information shared across material boundaries is the expert's anonymous choice of area, method and criterion from fixed enumerations. Only the assigned peer sees this after first drafts are sealed. Legacy tickets keep their original contracts. The root may resolve factual objections with authorized evidence and test objections with a registered experiment. New test observations and owner decisions require Windows verification in the workbench. Original materials are still subject to each expert's grants.

### Reconnect before independent review

For an operator-requested removal of the local request and token limits, stop at a settled `REVIEW_PLAN` checkpoint before running the reviewer. Back up the unchanged project and verify its restored records. Start the new release in the original desktop conversation and reopen the workbench with the new build. Connecting creates fresh isolated seats. Check the project, launch reference, previous usage, new roles and digest before verifying the change with Windows Hello. Cancellation leaves the original grant and ledger intact. This recovery path is limited to a draft without pending calls, implementation approval or orders.

The new grant keeps reservations, measured and missing usage, deadlines, zero cash, source restrictions and the original project number. A null request and token pair denotes no project ceiling. It does not change any host or service limit. Old questions addressed to replaced roles stay in a read-only archive, available in a verified project window. Ask again if needed. The same coordinator must issue a fresh proposal for independent review. The operator must separately verify the reviewed implementation before dispatch.
