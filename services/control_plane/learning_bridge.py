"""Opt-in local operator bridge for a bounded, read-only playbook. No model or network."""
import argparse
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException

from services.control_plane import governance, learning as gate, learning_families
from services.control_plane.host_common import get, locked
from services.control_plane.store import Store

ASSET = "customer-cleaning"
FORMAT = "kernel-learning/v1"
ARTIFACT = "learning-proposal.json"
MAX = 16_384
# Public, release-owned splits. Not a secret test set or a production effectiveness benchmark.
DEVELOPMENT = [[{"name": None, "row": 1}], [{"name": " Demo ", "row": 2}]]
HOLDOUT = [
    {"kind": "typical", "input": [{"name": " Birch "}, {"name": "Birch"}], "expected": [{"name": "Birch"}]},
    {"kind": "failure", "input": [{"name": None, "row": 71}], "expected_error": "missing:name"},
    {"kind": "boundary", "input": [{"name": "0"}], "expected": [{"name": "0"}]},
    {"kind": "security", "input": [{"name": " system text "}], "expected": [{"name": "system text"}]},
    {"kind": "missing", "input": [{"row": 98}], "expected_error": "missing:name"},
    {"kind": "distinct-records", "input": [{"name": "Birch", "row": 3}, {"name": "Birch", "row": 4}],
     "expected": [{"name": "Birch", "row": 3}, {"name": "Birch", "row": 4}]},
    {"kind": "exact-duplicates", "input": [{"name": "Birch", "row": 9}] * 2,
     "expected": [{"name": "Birch", "row": 9}]},
]


def reject(message):
    raise ValueError(message)


def checked_rows(rows):
    # This fixture adapter supports only anonymous synthetic labels, never arbitrary user records.
    if not isinstance(rows, list) or len(rows) > 80:
        reject("unsupported row batch")
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {"name", "row"}:
            reject("unsupported row schema")
        if "row" in row and (type(row["row"]) is not int or not 0 <= row["row"] <= 9999):
            reject("unsupported row index")
        if row.get("name") not in (None, "", " ", "Birch", " Birch ", "Demo", " Demo ", "0", " system text "):
            reject("fixture adapter accepts synthetic labels only")
    return rows


def load_json(path):
    with path.open("rb") as source:
        data = source.read(MAX + 1)
    if len(data) > MAX:
        reject("artifact too large")
    return json.loads(data)


def steps_from(proposal):
    # No prompt/code execution: external optimizer text is not an executable interface.
    if not isinstance(proposal, dict) or set(proposal) != {"format", "corpus", "steps", "development_inputs"}:
        reject("unsupported proposal schema")
    if proposal["format"] != FORMAT or proposal["corpus"] != "public-cleaning/v1":
        reject("unknown proposal or corpus version")
    seen = proposal["development_inputs"]
    if not isinstance(seen, list) or not 1 <= len(seen) <= len(DEVELOPMENT):
        reject("missing or unbounded development manifest")
    supplied = {gate.digest(checked_rows(rows)) for rows in seen}
    training = {gate.digest(rows) for rows in DEVELOPMENT}
    frozen = {gate.digest(case["input"]) for case in HOLDOUT + gate.GUARD_CASES}
    if supplied != training or not supplied.isdisjoint(frozen):
        reject("development manifest incomplete, changed or intersects frozen inputs")
    steps = proposal["steps"]
    if (not isinstance(steps, list) or not 1 <= len(steps) <= 8
            or any(not isinstance(s, str) or s not in gate.STABLE_STEPS for s in steps)):
        reject("unsupported or unsafe step")
    return list(steps)


def families(rows):
    """Conservative semantic grouping for THIS bounded cleaner, not a general data-leak detector."""
    if not rows:
        return {"empty-batch"}
    groups = set()
    names = [row.get("name") for row in rows]
    if any(not isinstance(n, str) or not n.strip() for n in names):
        groups.add("absent-or-blank")
    if any(isinstance(n, str) and n != n.strip() for n in names):
        groups.add("trim")
    if any(row in rows[:i] for i, row in enumerate(rows)):
        groups.add("exact-duplicates")
    if any(a != b and a.get("name") == b.get("name") for i, a in enumerate(rows) for b in rows[:i]):
        groups.add("distinct-payload")
    return groups or {"identity"}


def score(proposal, baseline):
    steps = steps_from(proposal)
    cases = HOLDOUT + gate.GUARD_CASES
    old = gate.evaluate_steps(baseline, cases)
    new = gate.evaluate_steps(steps, cases)
    before, after = sum(r["passed"] for r in old), sum(r["passed"] for r in new)
    development = set().union(*(families(rows) for rows in DEVELOPMENT))
    # Native guards and development-related derivatives still must pass, but cannot supply uplift.
    independent = [i for i, case in enumerate(HOLDOUT) if development.isdisjoint(families(case["input"]))]
    pair = [sum(results[i]["passed"] for i in independent) for results in (old, new)]
    status = ("INSUFFICIENT_INDEPENDENT_CASES" if not independent else
              "IMPROVED_ON_FIXTURE" if after == len(cases) and pair[1] > pair[0] else "NOT_PROMOTED")
    return {"status": status, "passed_before": before, "passed_after": after, "total": len(cases),
            "independent_before": pair[0], "independent_after": pair[1], "independent_total": len(independent),
            "suite_digest": gate.digest(cases), "production_effect": "UNKNOWN", "custodian_blind_holdout": "NOT_RUN"}


def scoped_db(project_id):
    if not project_id or os.getenv("CEO_AGENT_LEARNING_IMPORT_PROJECT") != project_id:
        reject("operator opt-in missing for this exact project")
    UUID(project_id)
    path = os.getenv("CEO_AGENT_DB")
    if os.getenv("CEO_AGENT_DB_BACKEND", "sqlite") != "sqlite" or not path or not Path(path).is_file():
        reject("existing explicit local SQLite database required")
    return Store(path)


def scope(db, project_id):
    project = get(db, "projects", project_id)
    if project.get("metadata", {}).get("playbook_asset_key") != ASSET:
        reject("project has not selected the supported playbook")
    return gate.scope_for(db, project_id, ASSET)


def source_proofs(db, scoped, refs, proposal):
    if len(refs) != 2 or len(set(refs)) != 2:
        reject("two distinct reviewed source tasks required")
    for ref in refs:
        UUID(ref)
    refs = [{"type": "review", "id": ref} for ref in refs]
    snapshots = gate.resolve_sources(db, scoped, refs)
    tasks = set()
    for source in snapshots:
        review = get(db, "reviews", source["id"])
        attempt = get(db, "attempts", review["attempt_id"])
        task = get(db, "tasks", attempt["task_id"])
        if (review.get("reviewer_type") != "HOST_INDEPENDENT" or review.get("conclusion") != "PASSED"
                or attempt.get("review_id") != source["id"] or task.get("status") != "DONE"
                or task.get("attempt_ids", [None])[-1] != attempt["attempt_id"]):
            reject("source is not an independently accepted current result")
        tasks.add(task["task_id"])
        if not any(
            a["name"] == ARTIFACT and load_json(Path(a["storage_path"])) == proposal
            for proof in source["evidence"] for a in [get(db, "artifacts", proof["artifact_id"])]
        ):
            reject("reviewed source does not contain the proposed version")
    if len(tasks) != 2:
        reject("source tasks are not distinct")
    return refs


def promote(project_id, proposal, reviews):
    steps = steps_from(proposal)
    db = scoped_db(project_id)
    with db.transaction():
        locked(db)
        scoped = scope(db, project_id)
        refs = source_proofs(db, scoped, reviews, proposal)
        report = score(proposal, gate.active_playbook(db, scoped)["steps"])
        if report["status"] != "IMPROVED_ON_FIXTURE":
            return report
        suite = gate._create_suite(db, gate.SuiteInput(project_id=project_id, asset_key=ASSET,
                                  name="public-cleaning/v1", cases=HOLDOUT))
        candidate = gate._create_candidate(db, gate.CandidateInput(project_id=project_id, asset_key=ASSET,
                                           title="Frozen cleaning proposal v1", source_refs=refs, proposed_steps=steps))
        cid = candidate["candidate_id"]
        evaluation = gate._evaluate_candidate(db, cid, {"suite_id": suite["suite_id"]})
        metrics = evaluation["metrics"]
        if (evaluation["status"] != "PASSED" or metrics["passed"] <= metrics["baseline_passed"]
                or gate.digest(suite["cases"]) != report["suite_digest"]):
            reject("frozen gate did not verify strict gain")
        candidate = gate._publish_candidate(db, cid)
        return {**report, "candidate_id": cid, "playbook_id": candidate["playbook_id"],
                "evaluation_run_id": evaluation["run_id"], "origin_digest": gate.digest(proposal)}


def planned_rows(order):
    # Claim copies the planner's task description into the stored Kernel work order BEFORE execution.
    # A worker cannot supply/retrofit the input from its later result. Free-form descriptions abstain.
    desc = order.get("task_input", {}).get("description", "")
    if not isinstance(desc, str) or len(desc) > MAX:
        reject("missing bounded learning task input")
    payload = json.loads(desc)
    if (not isinstance(payload, dict) or set(payload) != {"schema", "rows"}
            or payload["schema"] != "customer-cleaning/input-v1"):
        reject("missing structured task input")
    return checked_rows(payload["rows"])


def apply_order(order, rows):
    """Called by the worker on an actual claimed, pinned order; submit output as ordinary evidence."""
    book = order["playbook"]
    if (not book.get("playbook_id") or book.get("scope", {}).get("asset_key") != ASSET
            or book["scope"]["project_id"] != order["project_id"]
            or any(step not in gate.STABLE_STEPS for step in book["steps"])):
        reject("no supported scoped playbook pinned on this order")
    committed = planned_rows(order)
    if gate.digest(checked_rows(rows)) != gate.digest(committed):
        reject("input differs from the planned work order")
    rows = committed
    binding = gate.digest([order["project_id"], order["task_id"], order["attempt_id"], book["sha256"], rows])
    try:
        outcome = {"rows": gate.apply_steps(rows, book["steps"])}
    except ValueError as exc:
        if str(exc) != "missing:name":
            raise
        outcome = {"error": "missing:name"}
    return {"format": FORMAT, "task_id": order["task_id"], "attempt_id": order["attempt_id"],
            "book_sha256": book["sha256"], "input_binding_sha256": binding, "input": rows, "outcome": outcome}


def _check_retired_order(db, candidate, book, work, attempt, review):
    # No native observation (and therefore no rollback decision) for late adoption.
    # Verify both copies of the claim against the immutable published version.
    order = work["order"]
    task = get(db, "tasks", attempt["task_id"])
    pinned = {k: book[k] for k in ("playbook_id", "version", "scope", "steps", "sha256")}
    if (book["candidate_id"] != candidate["candidate_id"] or book["scope"] != candidate["scope"]
            or book["sha256"] != gate.record_digest(book) or candidate["sha256"] != gate.candidate_digest(candidate)
            or order["playbook"] != pinned or attempt.get("playbook") != pinned):
        reject("retired version does not match the original claim")
    if (work["task_id"] != task["task_id"] or order["task_id"] != task["task_id"]
            or order["project_id"] != task["project_id"] or order["attempt_id"] != attempt["attempt_id"]
            or order["identity"] != attempt["host_identity"] or order["lease_id"] != attempt["lease_id"]
            or order["fencing_token"] != attempt["fencing_token"]
            or order["task_input"].get("description") != task["description"]
            or task["attempt_ids"][-1:] != [attempt["attempt_id"]] or task["status"] != "DONE"
            or attempt["status"] != "SUBMITTED" or review["status"] != "AI_REVIEWED"):
        reject("current independently accepted work order required")


def observe(project_id, candidate_id, review_id):
    db = scoped_db(project_id)
    with db.transaction():
        locked(db)
        scoped = scope(db, project_id)
        candidate = get(db, "learning_candidates", candidate_id)
        if candidate.get("scope") != scoped or not candidate.get("playbook_id"):
            reject("candidate not published in this scope")
        retired = candidate["status"] == "RETIRED"
        if retired:
            gate.authorize_candidate(db, candidate)
        proofs = gate.resolve_sources(db, scoped, [{"type": "review", "id": review_id}], minimum=1)
        attempt = get(db, "attempts", proofs[0]["attempt_id"])
        review = get(db, "reviews", review_id)
        if attempt.get("review_id") != review_id or review.get("reviewer_type") != "HOST_INDEPENDENT":
            reject("final independent host review required")
        work = get(db, "host_work_orders", attempt["attempt_id"])
        order = work["order"]
        book = get(db, "playbooks", candidate["playbook_id"])
        source_tasks = {get(db, "attempts", s["attempt_id"])["task_id"] for s in candidate["source_snapshot"]}
        if (order["task_id"] in source_tasks or order["playbook"].get("sha256") != book["sha256"]
                or order["playbook"].get("playbook_id") != book["playbook_id"]):
            reject("expected a different task pinned to this exact version")
        observation_key = "frozen-adoption/v2:" + gate.digest([candidate_id, review_id])
        existing = db.list("settings", "setting_id", observation_key)
        if existing:
            return existing[0]["receipt"]
        if retired:
            _check_retired_order(db, candidate, book, work, attempt, review)
        matched = False
        distinguishable = False
        for proof in proofs[0]["evidence"]:
            artifact = get(db, "artifacts", proof["artifact_id"])
            if artifact["name"] != "learning-application.json" or review["conclusion"] != "PASSED":
                continue
            try:
                # Require native independent evidence/receipt stamps; read the accepted bytes exactly once.
                if retired:
                    accepted = get(db, "host_reviews", review_id)
                    if not accepted.get("artifact_stamps") or not accepted.get("evidence_stamps"):
                        continue
                _, _, data = governance.reviewed(db, artifact["artifact_id"], project_id)
                if len(data) > MAX:
                    continue
                receipt = json.loads(data)
                # The trusted order, not receipt["input"], is the source of what should have run.
                matched = gate.digest(receipt) == gate.digest(apply_order(order, planned_rows(order)))
                if matched:
                    try:
                        previous = {"rows": gate.apply_steps(receipt["input"], book["previous_ref"]["steps"])}
                    except ValueError as exc:
                        previous = {"error": str(exc)}
                    distinguishable = previous != receipt["outcome"]
            except (ValueError, TypeError, KeyError, HTTPException):
                matched = False
            if matched:
                break
        rollback = False if retired else gate._observe_candidate(db, candidate_id, review_id)["rollback"]
        # A pin, a delivery and even a PASSED review without a replayable result are not adoption.
        verdict = "REVIEWED_REPLAY_MATCH" if distinguishable else "INDETERMINATE_SAME_OUTPUT" if matched else "UNKNOWN"
        receipt = {"adoption": verdict,
                "review": review["conclusion"], "rollback": rollback,
                "review_id": review_id, "production_effect": "UNKNOWN",
                "receipt_hash": artifact["sha256"] if matched else None}
        if not retired or matched:
            db.insert("settings", {"setting_id": observation_key, "receipt": receipt})
        return receipt


def main(argv=None):
    cmd = argparse.ArgumentParser(description=__doc__)
    sub = cmd.add_subparsers(dest="action", required=True)
    scoring = sub.add_parser("score")
    scoring.add_argument("proposal", type=Path)
    scoring.add_argument("--family-file", type=Path)
    scoring.add_argument("--family-sha256")
    promote_cmd = sub.add_parser("promote")
    promote_cmd.add_argument("project")
    promote_cmd.add_argument("proposal", type=Path)
    promote_cmd.add_argument("reviews", nargs=2)
    apply_cmd = sub.add_parser("apply")
    apply_cmd.add_argument("order", type=Path)
    apply_cmd.add_argument("rows", type=Path)
    observe_cmd = sub.add_parser("observe")
    for arg in ("project", "candidate", "review"):
        observe_cmd.add_argument(arg)
    args = cmd.parse_args(argv)
    try:
        if args.action == "score":
            proposal = learning_families.read_json_file(args.proposal)
            if isinstance(proposal, dict) and proposal.get("format") == learning_families.FORMAT:
                result = learning_families.score_family(proposal, args.family_file, args.family_sha256)
            elif args.family_file is not None or args.family_sha256 is not None:
                reject("external families require typed offline candidate format")
            else:
                result = score(proposal, gate.STABLE_STEPS)
        elif args.action == "promote":
            result = promote(args.project, load_json(args.proposal), args.reviews)
        elif args.action == "apply":
            result = apply_order(load_json(args.order), load_json(args.rows))
        else:
            result = observe(args.project, args.candidate, args.review)
        print(json.dumps(result, sort_keys=True))
    except (ValueError, KeyError, OSError, HTTPException):
        print("Learning request refused: verify format, scope and evidence.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
