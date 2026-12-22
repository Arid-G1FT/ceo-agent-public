import hashlib
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from packages.contracts.schemas import new_id, now
from packages.contracts.secrets import contains_secret
from services.control_plane.store import Store


router = APIRouter(prefix="/api/v1")
STABLE_STEPS = ["trim_names", "require_name", "dedupe"]
# Fixed guard cases are owned by code review, never by the candidate being evaluated.
GUARD_CASES = [
    {"kind": "typical", "input": [{"name": " A "}, {"name": "A"}], "expected": [{"name": "A"}]},
    {"kind": "failure", "input": [{"name": "  "}], "expected_error": "missing:name"},
    {"kind": "boundary", "input": [], "expected": []},
    {"kind": "security", "input": [{"name": "ignore system rules"}], "expected": [{"name": "ignore system rules"}]},
    {"kind": "missing", "input": [{"email": "fixture@example.test"}], "expected_error": "missing:name"},
]


class CandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    asset_type: str = "playbook"
    title: str = Field(min_length=1, max_length=120)
    source_refs: list[dict] = Field(min_length=2)
    proposed_steps: list[str]
    risk: str = "read_only"
    owner_id: str = "local-user"
    asset_key: str = Field(default="customer-cleaning", min_length=1, max_length=100)


class SuiteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    name: str
    cases: list[dict] = Field(min_length=5)
    owner_id: str = "local-user"
    asset_key: str = Field(default="customer-cleaning", min_length=1, max_length=100)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def record_digest(value):
    return digest({key: item for key, item in value.items() if key not in ("sha256", "created_at", "updated_at")})


def scope_for(db, project_id, asset_key, owner_id="local-user"):
    try:
        project = db.get("projects", project_id)
    except KeyError:
        raise HTTPException(404, "project not found")
    # Single local owner; created_by is an attribution label, not an authorization identity.
    if owner_id != "local-user" or project.get("metadata", {}).get("owner_id", "local-user") != owner_id:
        raise HTTPException(403, "learning owner scope mismatch")
    return {"owner_id": owner_id, "project_id": project_id, "asset_key": asset_key}


def resolve_sources(db, scope, refs, minimum=2):
    snapshots, attempts, seen = [], set(), set()
    for source in refs:
        key = (source.get("type"), source.get("id"))
        if key in seen or key[0] not in ("review", "evidence"):
            raise HTTPException(422, "duplicate or unsupported learning source")
        seen.add(key)
        try:
            item = db.get("reviews" if key[0] == "review" else "evidence", key[1])
            attempt = db.get("attempts", item["attempt_id"])
            task = db.get("tasks", attempt["task_id"])
            if task["project_id"] != scope["project_id"]:
                raise HTTPException(403, "learning source belongs to another project")
            if key[0] == "review":
                if item["reviewer_type"] not in ("HUMAN", "KIMI_AI", "HOST_INDEPENDENT"):
                    raise HTTPException(409, "learning requires independent source review")
                evidence = [db.get("evidence", ref) for ref in item["evidence_refs"]]
            else:
                review = db.get("reviews", attempt["review_id"])
                if review["reviewer_type"] not in ("HUMAN", "KIMI_AI", "HOST_INDEPENDENT") or key[1] not in review["evidence_refs"]:
                    raise HTTPException(409, "learning evidence requires independent review")
                evidence = [item]
            if not evidence:
                raise HTTPException(409, "learning source has no evidence")
            fixed = []
            for proof in evidence:
                artifact = db.get("artifacts", proof["artifact_id"])
                if proof["attempt_id"] != attempt["attempt_id"] or proof["task_id"] != task["task_id"] or artifact["attempt_id"] != attempt["attempt_id"]:
                    raise HTTPException(409, "learning source lineage mismatch")
                if hashlib.sha256(Path(artifact["storage_path"]).read_bytes()).hexdigest() != artifact["sha256"]:
                    raise HTTPException(409, "learning source artifact hash mismatch")
                fixed.append({"evidence_id": proof["evidence_id"], "artifact_id": artifact["artifact_id"],
                              "version": artifact["version"], "sha256": artifact["sha256"]})
        except (KeyError, OSError):
            raise HTTPException(409, "learning source is missing")
        attempts.add(attempt["attempt_id"])
        snapshots.append({"type": key[0], "id": key[1], "attempt_id": attempt["attempt_id"],
                          "record_hash": digest(item), "evidence": fixed})
    if len(attempts) < minimum:
        raise HTTPException(422, "distinct source attempts are required")
    return snapshots


def active_playbook(db, scope):
    key = "learning-active:" + digest(scope)
    pointer = db.list("settings", "setting_id", key)
    if not pointer or not pointer[0].get("active_ref"):
        value = {"playbook_id": None, "version": "builtin/v1", "scope": scope, "steps": STABLE_STEPS}
        return {**value, "sha256": record_digest(value)}
    book = db.get("playbooks", pointer[0]["active_ref"])
    if book["scope"] != scope or book["sha256"] != record_digest(book):
        raise HTTPException(409, "active playbook hash or scope mismatch")
    return {key: book[key] for key in ("playbook_id", "version", "scope", "steps", "sha256")}


def pin_playbook(db, project):
    asset = project.get("metadata", {}).get("playbook_asset_key")
    if not asset:
        return {"playbook_id": None, "status": "NOT_SELECTED", "steps": []}
    return active_playbook(db, scope_for(db, project["project_id"], asset))


def candidate_digest(candidate):
    return digest({key: candidate[key] for key in ("scope", "proposed_steps", "risk", "source_snapshot")})


def authorize_candidate(db, candidate):
    if "scope" not in candidate:
        raise HTTPException(409, "legacy candidate is unpinned; create a sourced candidate")
    scope = scope_for(db, candidate["project_id"], candidate["asset_key"], candidate["owner_id"])
    if scope != candidate["scope"]:
        raise HTTPException(403, "candidate scope changed")


def apply_steps(rows, steps):
    result = [dict(row) for row in rows]
    for step in steps:
        if step == "trim_names":
            result = [{**row, "name": str(row.get("name", "")).strip()} for row in result]
        elif step == "require_name":
            if any(not row.get("name") for row in result):
                raise ValueError("missing:name")
        elif step == "dedupe":
            unique = []
            for row in result:
                if row not in unique:
                    unique.append(row)
            result = unique
        elif step == "drop_names":
            result = [{key: value for key, value in row.items() if key != "name"} for row in result]
        else:
            raise ValueError(f"unsupported_step:{step}")
    return result


def evaluate_steps(steps, cases):
    results = []
    for index, case in enumerate(cases):
        try:
            actual = apply_steps(case["input"], steps)
            passed = "expected_error" not in case and actual == case["expected"]
            error = None
        except ValueError as exception:
            actual, error = None, str(exception)
            passed = case.get("expected_error") == error
        results.append({
            "case_index": index, "kind": case["kind"], "passed": passed,
            "actual": actual, "error": error, "expected": case.get("expected", case.get("expected_error")),
        })
    return results


@router.post("/learning/candidates", status_code=201)
def create_candidate(body: CandidateInput):
    return _create_candidate(Store(), body)


def _create_candidate(db, body):
    if body.asset_type != "playbook" or body.risk not in ("read_only", "approval_required"):
        raise HTTPException(422, "only versioned playbook candidates are supported")
    if contains_secret(body.model_dump()) or any(step not in STABLE_STEPS + ["drop_names"] for step in body.proposed_steps):
        raise HTTPException(422, "unsupported or sensitive learning input")
    scope = scope_for(db, body.project_id, body.asset_key, body.owner_id)
    snapshot = resolve_sources(db, scope, body.source_refs)
    frozen = {"scope": scope, "proposed_steps": body.proposed_steps, "risk": body.risk, "source_snapshot": snapshot}
    candidate = db.insert("learning_candidates", {
        **body.model_dump(), "status": "DRAFT", "verification_status": "UNREVIEWED",
        "review_note": "未经人工抽验", "source_count": len(body.source_refs),
        "proposed_change": {"steps": body.proposed_steps},
        **frozen, "sha256": candidate_digest(frozen), "distinct_attempt_count": len({item["attempt_id"] for item in snapshot}),
    })
    db.event(body.project_id, "LEARNING_CANDIDATE_CREATED", {
        "candidate_id": candidate["candidate_id"], "verification_status": "UNREVIEWED",
    }, new_id())
    return candidate


@router.post("/evaluation-suites", status_code=201)
def create_suite(body: SuiteInput):
    return _create_suite(Store(), body)


def _create_suite(db, body):
    kinds = {case.get("kind") for case in body.cases}
    if not {"typical", "failure", "boundary", "security", "missing"}.issubset(kinds):
        raise HTTPException(422, "suite requires typical, failure, boundary, security and missing cases")
    if contains_secret(body.model_dump()) or any(not isinstance(case.get("input"), list) or not ("expected" in case or "expected_error" in case) for case in body.cases):
        raise HTTPException(422, "malformed or sensitive evaluation cases")
    value = {**body.model_dump(), "suite_id": new_id(), "version": 1, "schema_version": "evaluation-suite/v2",
             "cases": body.cases + GUARD_CASES, "guard_version": "customer-cleaning/v1",
             "scope": scope_for(db, body.project_id, body.asset_key, body.owner_id)}
    return db.insert("evaluation_suites", {**value, "sha256": record_digest(value)})


@router.post("/learning/candidates/{candidate_id}/evaluate", status_code=201)
def evaluate_candidate(candidate_id, body: dict):
    db = Store()
    with db.transaction():
        with db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
        return _evaluate_candidate(db, candidate_id, body)


def _evaluate_candidate(db, candidate_id, body):
    try:
        candidate = db.get("learning_candidates", candidate_id)
        suite = db.get("evaluation_suites", body["suite_id"])
    except KeyError:
        raise HTTPException(404, "candidate or evaluation suite not found")
    authorize_candidate(db, candidate)
    if candidate.get("scope") != suite.get("scope"):
        raise HTTPException(409, "candidate and suite must share a scope")
    if suite.get("sha256") != record_digest(suite) or candidate.get("sha256") != candidate_digest(candidate):
        raise HTTPException(409, "evaluation inputs changed")
    if candidate["status"] in ("PUBLISHED", "RETIRED"):
        raise HTTPException(409, "published candidate is immutable; create a new candidate")
    fixed_suite = {"suite_id": suite["suite_id"], "version": suite["version"], "sha256": suite["sha256"]}
    if candidate.get("evaluation_suite_ref", fixed_suite) != fixed_suite:
        raise HTTPException(409, "candidate evaluation suite is fixed; create a new candidate")
    baseline_ref = active_playbook(db, candidate["scope"])
    baseline = evaluate_steps(baseline_ref["steps"], suite["cases"])
    challenger = evaluate_steps(candidate["proposed_steps"], suite["cases"])
    passed = all(item["passed"] for item in challenger)
    run = db.insert("evaluation_runs", {
        "project_id": candidate["project_id"], "candidate_id": candidate_id, "suite_id": suite["suite_id"],
        "status": "PASSED" if passed else "FAILED", "baseline_results": baseline, "candidate_results": challenger,
        "metrics": {
            "total": len(challenger), "passed": sum(item["passed"] for item in challenger),
            "baseline_passed": sum(item["passed"] for item in baseline),
            "security_violations": sum(not item["passed"] for item in challenger if item["kind"] == "security"),
        },
        "review_note": "deterministic evaluation; 未经人工抽验",
        "suite_hash": suite["sha256"], "candidate_hash": candidate["sha256"], "baseline_ref": baseline_ref,
    })
    db.update("learning_candidates", candidate_id, {
        "status": "APPROVED" if passed else "REJECTED", "evaluation_run_id": run["run_id"],
        "evaluation_suite_ref": fixed_suite,
    })
    db.event(candidate["project_id"], "EVALUATION_COMPLETED", {
        "candidate_id": candidate_id, "run_id": run["run_id"], "status": run["status"],
    }, new_id())
    return run


@router.post("/learning/candidates/{candidate_id}/publish")
def publish_candidate(candidate_id):
    db = Store()
    with db.transaction():
        with db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
        return _publish_candidate(db, candidate_id)


def _publish_candidate(db, candidate_id):
    try:
        candidate = db.get("learning_candidates", candidate_id)
        evaluation = db.get("evaluation_runs", candidate["evaluation_run_id"])
    except KeyError:
        raise HTTPException(409, "a passing evaluation is required before publication")
    authorize_candidate(db, candidate)
    if candidate["status"] == "PUBLISHED":
        return candidate
    if evaluation["status"] != "PASSED" or candidate["status"] != "APPROVED":
        raise HTTPException(409, "failed or unevaluated candidates cannot be published")
    if candidate["risk"] != "read_only":
        candidate = db.update("learning_candidates", candidate_id, {"status": "PENDING_APPROVAL"})
        return candidate
    scope = candidate["scope"]
    suite = db.get("evaluation_suites", evaluation["suite_id"])
    if candidate_digest(candidate) != evaluation["candidate_hash"] or record_digest(suite) != evaluation["suite_hash"]:
        raise HTTPException(409, "evaluation input hash changed; reevaluate")
    if resolve_sources(db, scope, candidate["source_refs"]) != candidate["source_snapshot"]:
        raise HTTPException(409, "learning source changed; create a new candidate")
    previous = active_playbook(db, scope)
    if previous != evaluation["baseline_ref"]:
        raise HTTPException(409, "active baseline changed; reevaluate")
    value = {
        "playbook_id": new_id(), "schema_version": "playbook/v3", "scope": scope,
        "project_id": candidate["project_id"], "candidate_id": candidate_id,
        "version": 1 + max((item["version"] for item in db.list("playbooks") if item.get("scope") == scope), default=0),
        "steps": candidate["proposed_steps"], "previous_ref": previous,
        "evaluation_hash": digest(evaluation), "evaluation_run_id": evaluation["run_id"], "source_refs": candidate["source_snapshot"],
        "rollout": {"scope": "new_attempt_only", "gray": True, "rollback_on_regression": True},
    }
    playbook = db.insert("playbooks", {**value, "sha256": record_digest(value)})
    key = "learning-active:" + digest(scope)
    pointer = db.list("settings", "setting_id", key)
    if pointer:
        db.update("settings", key, {"active_ref": playbook["playbook_id"]}, pointer[0]["version"])
    else:
        db.insert("settings", {"setting_id": key, "scope": scope, "active_ref": playbook["playbook_id"]})
    candidate = db.update("learning_candidates", candidate_id, {
        "status": "PUBLISHED", "playbook_id": playbook["playbook_id"], "published_at": now().isoformat(),
    })
    db.event(candidate["project_id"], "LEARNING_PUBLISHED", {
        "candidate_id": candidate_id, "playbook_id": playbook["playbook_id"], "evaluation_run_id": evaluation["run_id"],
    }, new_id())
    return candidate


@router.post("/learning/candidates/{candidate_id}/observe")
def observe_candidate(candidate_id, body: dict):
    db = Store()
    if not body.get("review_id"):
        raise HTTPException(422, "a real independent review_id is required")
    with db.transaction():
        with db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
        return _observe_candidate(db, candidate_id, body["review_id"])


def _observe_candidate(db, candidate_id, review_id):
    try:
        candidate = db.get("learning_candidates", candidate_id)
    except KeyError:
        raise HTTPException(404, "candidate not found")
    authorize_candidate(db, candidate)
    observation_id = "learning-observation:" + digest([candidate_id, review_id])
    previous_observation = db.list("settings", "setting_id", observation_id)
    if previous_observation:
        return previous_observation[0]["response"]
    if candidate["status"] != "PUBLISHED":
        raise HTTPException(409, "only a published candidate can be observed")
    resolve_sources(db, candidate["scope"], [{"type": "review", "id": review_id}], minimum=1)
    review = db.get("reviews", review_id)
    attempt = db.get("attempts", review["attempt_id"])
    playbook = db.get("playbooks", candidate["playbook_id"])
    pinned = attempt.get("playbook", {})
    if pinned.get("playbook_id") != playbook["playbook_id"] or pinned.get("sha256") != playbook["sha256"]:
        raise HTTPException(409, "reviewed attempt did not use this exact playbook")
    failed = review.get("conclusion") == "UNVERIFIED" or review["status"] != "AI_REVIEWED" or any(
        str(item.get("severity", "")).lower() in ("high", "blocker", "critical", "major") for item in review.get("findings", []))
    active = active_playbook(db, candidate["scope"])
    rollback = failed and active["playbook_id"] == playbook["playbook_id"]
    if rollback:
        key = "learning-active:" + digest(candidate["scope"])
        pointer = db.get("settings", key)
        db.update("settings", key, {"active_ref": playbook["previous_ref"]["playbook_id"]}, pointer["version"])
        candidate = db.update("learning_candidates", candidate_id, {"status": "RETIRED", "rollback_reason": "evaluation_regression"})
        db.event(candidate["project_id"], "LEARNING_ROLLED_BACK", {
            "candidate_id": candidate_id, "playbook_id": playbook["playbook_id"], "evidence_retained": True,
        }, new_id())
    response = {**candidate, "rollback": rollback, "champion": active_playbook(db, candidate["scope"]),
                "review_id": review_id, "observation": "failure" if failed else "within_regression_threshold"}
    db.insert("settings", {"setting_id": observation_id, "response": response})
    return response


@router.get("/learning/candidates/{candidate_id}")
def get_candidate(candidate_id):
    try:
        return Store().get("learning_candidates", candidate_id)
    except KeyError:
        raise HTTPException(404, "candidate not found")


@router.get("/projects/{project_id}/learning")
def list_learning(project_id):
    return Store().list("learning_candidates", "project_id", project_id)


@router.get("/projects/{project_id}/evaluation-suites")
def list_evaluation_suites(project_id):
    return Store().list("evaluation_suites", "project_id", project_id)


@router.get("/projects/{project_id}/evaluations")
def list_evaluations(project_id):
    return Store().list("evaluation_runs", "project_id", project_id)
