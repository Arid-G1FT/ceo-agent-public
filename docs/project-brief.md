# Project brief and offline comparison evidence

## Read an engineering project

Open the **Briefing** page for a registered engineering project. The first panel answers three questions: **What was delivered? What needs my decision? What happens next?** Team selection remains below the brief. Opening the page does not create work, approve a plan or close a question.

- A submission is not independent acceptance. Where the current window permits it, the brief links to the artifact and the accepted order's review. Unknown or missing evidence stays unknown.
- An answered question can still need closure by its original sender. Use the existing project Q&A entry. A claim after an answer is not the same as a confirmed start, submission or resumption.
- The brief shows the server snapshot time and the extent of events it can associate with this round. A disconnected view is not a live progress report. The last-seen cursor is isolated by project and iteration.
- Usage comes from the current order ledger. Known inputs and outputs are separate from unmeasured reservations. Conflicting duplicate receipts are not counted. A worker's paired host-call intervals measure **occupancy**, not time spent generating tokens or independent work delivered. Missing spans do not imply zero. Owner effort is not inferred from calls or tokens.

## Check a local comparison archive

`scripts/check_trial_evidence.py` is an offline consistency checker. It does **not** launch models, perform deployments, contact providers, read a production database, approve results or schedule additional runs. No production measurements or comparative results are included.

A comparison uses one frozen input and one round in each of three independent workspaces: A (single agent), B (native subagents), C (deployed kernel). The bundled example is a learning application's correction/review workflow. Its checklist keys are `capture`, `correction`, `review_plan`, `persistence` and `regression`; define their pass conditions in the scope before comparing outcomes. Score both the first and final result as `PASS`, `FAIL`, `UNKNOWN` or `NOT_RUN`. Keep failures and unknowns. Owner minutes (briefing, questions, approval, intervention, acceptance) exclude waiting. Use `null` if unknown.

```sh
python scripts/check_trial_evidence.py manifest.json A-run.json B-run.json C-run.json
python -m pytest -q tests/v2_kernel/test_trial_evidence.py
```

- A protocol-1 manifest binds the state (`fixture` or `observed`), the exact base/kernel revisions, scope and settings. Attachments are sibling files identified by `{"file":"example.json","sha256":"<digest>"}`. Each evidence role requires different bytes. Shared controls include the model, reasoning mode and tools; observed declarations also include hardware, permission scope and resource limits.
- In observed mode the manifest includes an experiment ID and a typed deployment receipt. Each arm has a distinct run ID and workspace. The typed run receipt binds the manifest, arm, mode, time interval and digest of the quality/owner/unattended assessment. The kernel arm also binds the deployed revision. Each typed envelope points to a separately archived source. See the **synthetic test fixtures** for complete field names.
- Missing arms produce `INCOMPLETE`; a full fixture produces `FIXTURE_ONLY`. Untyped evidence is not scored. Contradictory metadata, a changed attachment or reused evidence is rejected. Even a complete match yields only `METADATA_MATCHED_PROVENANCE_UNVERIFIED`: matching bytes and declarations neither authenticate the producer nor establish genuine deployment, equal conditions, accepted work or a speedup. Production verification and any comparative claim require independent review outside this checker.

Keep real source receipts and any sensitive inputs out of the repository. Use local copies and redacted, independently verifiable evidence when conducting an authorized comparison.
