# Kernel acceptance protocol v1

This is a development evaluation, not a benchmark claim. Input, rubric, fault classes, human metrics, comparison conditions and split are frozen in `protocol-v1.json`. The public learning pack consists of two offline artifacts: an index and a companion note; each must be inspected against its own original by someone other than the submitter. A successful technical check never means that an owner accepted the deliverable.

| Layer | What is observable | Boundary |
| --- | --- | --- |
| Deterministic contracts | Scope, participant/vote handling, state transitions, isolation and idempotency in disposable stores | Synthetic roles, replies and clocks where fixtures provide them |
| Isolated integration | Run a fresh Kernel, read the same work order over real loopback HTTP and, when enabled, its compiled workbench in Chromium; compare phases to original actions | Fixture-backed actions, not a real owner or host hierarchy |
| Faults | Denied sandbox capability, interrupted model, lost lead, expired lease, duplicate action, stale and cross-project evidence | Mark cross-host recovery unknown unless actually witnessed; do not relabel a fixture as a model interruption in production |
| Real host and production | Watch a real host dispatch root → lead → at least two workers; inspect actual original artifacts and independent review. In a separate consented production trial, compare with manually coordinated Codex conversations | Not run by CI. Never credit a web page produced outside the Kernel |

**Freeze and compare.** Before opening either arm, record an independent task ID, material/rubric digests, revision, OS, host/build, settings, budget, clock policy, stop rule and allowed actions. Keep participants' workspaces separate. The public case is disclosed development data, not held out. An independent steward must commit the digest of *unseen* inputs and rubric before candidate selection, keep the cases out of the development repo, and reveal only once. A published hash without independent custody or timing establishes neither. Do not erase failed, missing or inconclusive attempts. If the implementation changes, keep the original result and use a fresh holdout.

**Human comparison.** The baseline is a person using separate Codex conversations, copying handoffs and checking status themselves. Compare against a Kernel team on the same task/settings; do not compare competing ADEs. Measure explicit launch to bound start, actual manual confirmations, active owner minutes (union of recorded intervals), repeat explanations, manual pastes/context switches and progress queries. Pair first/final quality, skipped work, rework and recovery with real provider cost. No proxy minutes, assumed zeros or token-based time savings. Include the denominator for state agreement. A knowledge system, paper or software project counts in the production tier only with its own scoped end-to-end Kernel evidence and consent; none of these projects is included as public input.

**Compatibility.** `scripts/check_trial_evidence.py` remains the existing offline three-arm evidence checker. Its A/B/C labels and schema do **not** describe this two-arm human baseline; never relabel a run to make it fit. Use it unchanged for compatible archived inputs; even matching metadata is not authenticated production proof.

## Reproduce the development gate

Use a clean checkout, Python 3.12 with the same test dependencies as the Kernel workflow, and a new output file **outside** the repository. From the repo root:

```sh
python -m evaluation.kernel_acceptance.run --out ../kernel-development.json
```

This runs the scoped deterministic and fault tests and an actual HTTP server on a new loopback port. No external provider is contacted. For the browser layer, build the current checkout's locked workbench with Node 24 and `VITE_KERNEL_BUILD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` (the existing synthetic workbench build identity; **not** a deployed revision). Install the lockfile-matching Chromium with `node node_modules/playwright/cli.js install chromium` from `apps/web`, then run from the root:

```sh
python -m evaluation.kernel_acceptance.run --browser --out ../kernel-development-browser.json
```

The path is exclusive: an existing report is never overwritten. The report starts as unfinished, preserves failures and actual fixture event references, and lists every selected case separately. A skip, missing call, error or missing observation never passes the selected gate. Without `--browser`, Chromium is explicitly not run. A real loopback HTTP call registers the project and submits its unchanged scope. Replaying the same test approval invokes the simulated verifier only once; this is **not a human confirmation count**. Two distinct assigned synthetic seats then claim, start and submit their own artifact; a separate synthetic reviewer reads the original bytes. Registration-to-start seconds bind the original registration and start event; they describe this disposable Kernel only, not user launch time. Per-attempt event IDs and HTTP order snapshots are retained; with `--browser` the rendered first order is independently read at all four stages. No public screenshots, personal logs or raw packet contents are necessary.

The result is scoped to the checked-out revision and frozen **development** inputs. A clean checkout is necessary for comparison. Use the successful-vs-failed checkpoint denominator, not the number of green unit tests, for state agreement. Report missing receipts as unknown. A project marked complete by these role fixtures is not deployment, real-host dispatch, manual-baseline performance, independent held-out acceptance, or proof of time saved. Compatible archived three-arm trials continue to use the existing evidence checker; human baseline and production outcomes remain unmeasured.

### Independent custodian: holdout (not part of the development gate)

A person who did not author or tune the candidate holds the undisclosed inputs and grading rubric on separate private storage. Never commit them or the custody directory. From the checkout use `python -m evaluation.kernel_acceptance.holdout` with these operations in order:

1. `seal --dir <new-private-dir> --inputs <unseen-file> --rubric <unseen-rubric>`. Before implementation selection, retain the returned receipt digest with an independent timestamp/witness; do not share the material with developers.
2. Once A–E have been reviewed and integrated, check out the clean candidate. `lock --dir <dir> --seal-sha <original-seal-digest> --component A=<merge-SHA> ... --component E=<merge-SHA>` (supply each of A/B/C/D/E separately). All five supplied commits must be ancestors of the checked-out version. The maintainer must confirm their identities; ancestry alone does not demonstrate acceptance. Again record the emitted candidate-receipt digest independently.
3. `reveal --dir <dir> --seal-sha <original-seal-digest> --candidate-sha <candidate-receipt-digest> --inputs <file> --rubric <file>` in the unchanged clean checkout. A mismatch or interrupted reveal is retained, never rewritten; do not copy or delete the directory to try again. A successful digest match permits independent scoring; **it is not itself a trial or a score**. Only then run each pre-registered arm once and retain original measurements, failures and the independent verdict outside the repository.

This utility records bytes and chronology, not the identity of the custodian, a trustworthy wall clock, a legally signed attestation, or whether someone copied a directory. Independently retained commitments and a separate reviewer are required. No holdout contents, production use or owner-effort results ship with this repository.

### Concrete development denominator

The receipt starts with all **16** HTTP-only (or **17** browser-enabled) concrete pytest node IDs, including all six stale-evidence cases, individually unverified. An empty collection, deselection, skipped phase, missing result, duplicate collection/phase or unregistered case cannot turn the gate green. Fixture observations alone are insufficient. The unselected browser layer is recorded as NOT_RUN. A case rename or a new parameter requires an explicit reviewed inventory change; a green pytest exit code is not a replacement for matching the frozen set.

The integrated scenario requires the real project's receipt-trail projection. At nine comparable checkpoints it validates each recorded reference against its original order, attempt, artifact or independent review. After the original reviews, it changes a synthetic evidence statement without changing IDs: the historical review must remain visible but must no longer count as current. Restoring the exact original must restore the same review reference. These technical receipts are not owner acceptance or a held-out score.
