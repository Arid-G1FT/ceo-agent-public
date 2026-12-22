# Bounded offline rule evaluation

The cleaning bridge is unchanged. The same `score` CLI also accepts **versioned finite decision tables**:
```
python -m services.control_plane.learning_bridge score examples/learning/public-work-triage-v1.json
```
This public triage example scores two development and four held-out cases. The baseline and candidate both get 3/4 on the held-out groups: `NOT_PROMOTED`. That is a measured tie, not an inability to run and not a production result.

**Try another task without editing code.** A custodian freezes a family JSON file before candidate development. Follow the complete schema in [the triage family](../services/control_plane/learning_fixtures/work-triage-v1.json), and supply its independently recorded canonical SHA-256:
```
python -m services.control_plane.learning_bridge score candidate.json --family-file frozen-family.json --family-sha256 CUSTODIAN_DIGEST
```
Use `SHA256(UTF8(json.dumps(family, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))` for the digest. Never obtain the trusted pin *only* from the candidate. Keep hidden labels with a separate reviewer if genuine blindness matters; this tool validates a pin and partitions, not chronology, independence of the custodian, or what the author previously saw.

- **Custodian-owned family:** `format=kernel-eval-family/v1`, versioned `id`, `adapter=ordered-enum-rules/v1`, enumerated `features` and `labels`, fixed `baseline`, `group_by`, `development`, `holdout`. Each case has a unique `id`, exactly one value for each feature under `inputs`, and one `expected` label. Choose meaningful group keys before development (not random identifiers). Inputs and groups cannot overlap across partitions; repeated input cases or IDs are refused. Use public symbolic labels, not personal records.
- **Author-owned candidate:** `format=kernel-rule-candidate/v1`, exact family ID and `family_sha256`, complete `development_cases` declaration, `program`. See [candidate example](../examples/learning/public-work-triage-v1.json). A program has `rules` and `otherwise`: the first `when` map whose exact feature/value pairs all match returns its `then` label. The candidate cannot supply scoring, labels, tests, a baseline, a path, code or an executable plugin. No arbitrary imports, commands, expressions, plugins or model calls.
- **Boundaries:** 16 KiB per JSON input, at most 8 features, 16 values per feature, 16 labels, 32 rules per program, 64 cases per split. Unknown evaluator or incompatible schema exits 2. An empty holdout is explicitly unmeasured. Both versions run on exactly the same cases. Positive fixture evidence requires every development/holdout case to pass, strict held-out gain and no matched development repair supplying all gains. This conservative last check can withhold genuine generalization; it cannot prove semantic novelty on its own.
- **Score ≠ release ≠ adoption.** This adapter is a read-only offline evaluator. It opens no Kernel DB and **cannot publish, alter a work order, or record adoption**. Even `IMPROVED_ON_DECLARED_FIXTURE` is not evidence of real-world reuse. A typed rule publishing/execution adapter would separately need owner scope, independent approval, a pinned input, replayable reviewed execution on a later task and rollback. Do not feed typed programs to the existing cleaner's release gate. Sealed holdout, production effects and user time savings are unverified.

Tests: `python -m pytest -q tests/v3/test_learning_family_cli.py tests/v3/test_frozen_learning_bridge.py`. The actual command is exercised in a subprocess with a nonexistent DB, plus good and bad candidates, structural negatives, a novel independently pinned synthetic domain and the existing cleaning fixture.
