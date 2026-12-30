"""Read-only evidence for the current round, never a grant or a dispatch decision."""


from datetime import datetime

from fastapi import HTTPException
from . import governance


# Shared across an entire board refresh, never cached across reads. A focused
# read checks only one order and can spend a larger but still finite budget.
def read_budget(focused=False):
    return {"bytes": (32 if focused else 4) * 1024 * 1024, "files": 96 if focused else 24}


def historical_pass(receipt, aid, rid):
    archived = receipt.get("response") or {}
    return (rid and archived.get("attempt_id") == aid and archived.get("review_id") == rid
            and archived.get("reviewer_type") == "HOST_INDEPENDENT" and archived.get("conclusion") == "PASSED")


def current_review(db, pid, aid, rid, artifacts, evidence, budget, receipt):
    if not historical_pass(receipt, aid, rid):
        return step("CONFLICT", "REVIEW_MISMATCH")
    if (not isinstance(receipt.get("artifact_stamps"), dict) or not isinstance(receipt.get("evidence_stamps"), dict)
            or set(receipt["artifact_stamps"]) != set(artifacts) or set(receipt["evidence_stamps"]) != set(evidence)):
        return step("UNVERIFIED", "REVIEW_STAMPS_UNAVAILABLE")
    try:
        for k in artifacts:
            if budget["files"] < 1 or budget["bytes"] < 1:
                return step("UNVERIFIED", "VERIFICATION_BUDGET")
            budget["files"] -= 1
            _, _, data = governance.reviewed(db, k, pid, max_bytes=budget["bytes"])
            budget["bytes"] -= len(data)
            del data
    except governance.OriginalProofError as exc:
        # Only a partial/failed read (or exceeding the bound) can exhaust bytes.
        if exc.exhausts_budget:
            budget["bytes"] = 0
        return step(exc.proof_status, exc.reason)
    except HTTPException as exc:
        if exc.detail == "accepted evidence no longer covers the submission":
            return step("CONFLICT", "REVIEWED_EVIDENCE_CHANGED")
        return step("UNVERIFIED", "REVIEW_NO_LONGER_VERIFIABLE")
    except (OSError, KeyError, TypeError, ValueError):
        budget["bytes"] = 0
        return step("UNVERIFIED", "REVIEW_NO_LONGER_VERIFIABLE")
    return step("RECORDED", "INDEPENDENT_PASS", rid)


def step(status, reason, ref=None):
    return {"status": status, "reason": reason, "ref": ref}


def record(db, table, key):
    if key:
        try:
            return db.get(table, key)
        except KeyError:
            pass
    return {}


def _iteration_id(record):
    iteration = record.get("iteration")
    value = iteration.get("id") if isinstance(iteration, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def approval_verification_time(receipt):
    timestamp = receipt.get("verified_at")
    if not isinstance(timestamp, str):
        return None
    value = timestamp.strip()
    # fromisoformat also accepts a bare date as midnight, without a recorded time.
    if value[10:11] not in ("T", "t", " "):
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp


def approval(state, result, instance):
    work = state["engineering"]
    receipt = work.get("receipt") or {}
    if not receipt:
        return step("MISSING", "NO_SCOPE_RECEIPT")
    # The first round omits iteration. An incomplete iteration cannot prove it.
    if any("iteration" in row and not _iteration_id(row) for row in (work, receipt)):
        return step("UNVERIFIED", "ROUND_ID_UNAVAILABLE")
    if not approval_verification_time(receipt):
        return step("UNVERIFIED", "APPROVAL_TIME_UNAVAILABLE")
    decision = receipt.get("decision")
    if not (receipt.get("digest") and decision and receipt.get("project_id") == state["project_id"]
            and receipt.get("instance") == instance and receipt.get("action") == "approve"
            and receipt.get("scope") == work.get("scope")
            and receipt.get("iteration") == work.get("iteration")
            and (state.get("activation") or {}).get("decision") == state.get("approval") == state.get("decision") == decision):
        return step("CONFLICT", "SCOPE_OR_ROUND_MISMATCH")
    status = result.get("implementation", {}).get("status")
    if state.get("revoked") or status not in ("ACTIVE", "COMPLETED"):
        return step("INACTIVE", "SCOPE_NOT_ACTIVE")
    return step("RECORDED", "SCOPE_RECEIPT", receipt["digest"])


def order_trail(db, pid, work, order, binding, budget=None):
    tid, aid = order["task_id"], order.get("attempt_id")
    stages = {key: step("MISSING", reason) for key, reason in (
        ("dispatch", "NO_BOUND_ORDER"), ("claim", "NO_CLAIM"), ("start", "NO_START_RECEIPT"),
        ("submission", "NO_SUBMISSION"), ("independent_review", "NO_INDEPENDENT_REVIEW"))}
    result = {"task_id": tid, "attempt_id": aid, "steps": stages, "historical_review_ref": None}

    def finish():
        result["first_gap"] = next((k for k, v in stages.items() if v["status"] != "RECORDED"), None)
        return result

    task = record(db, "tasks", tid)
    if task.get("project_id") != pid or task.get("task_id") != tid:
        stages["dispatch"] = step("CONFLICT", "ORDER_MISMATCH")
        return finish()
    stages["dispatch"] = step("RECORDED", "BOUND_ORDER", tid)
    if not aid:
        return finish()
    claim = record(db, "host_work_orders", aid)
    attempt = record(db, "attempts", aid)
    bound = claim.get("order") or {}
    if not (attempt.get("task_id") == claim.get("task_id") == bound.get("task_id") == tid
            and claim.get("attempt_id") == bound.get("attempt_id") == attempt.get("attempt_id") == aid
            and bound.get("project_id") == pid and (task.get("attempt_ids") or [None])[-1] == aid
            and binding.get("handoff") and bound.get("task_input", {}).get("planning") == binding["handoff"]):
        stages["claim"] = step("CONFLICT", "CLAIM_MISMATCH")
        return finish()
    stages["claim"] = step("RECORDED", "HOST_CLAIM", aid)
    if work.get("started", {}).get(aid):
        stages["start"] = step("RECORDED", "START_RECEIPT", aid)
    artifacts, evidence = attempt.get("artifact_ids") or [], attempt.get("evidence_ids") or []
    if artifacts or evidence or order.get("deliveries") or order.get("review_id"):
        asset_rows = [record(db, "artifacts", k) for k in artifacts]
        evidence_rows = [record(db, "evidence", k) for k in evidence]
        if (artifacts and evidence and artifacts == order.get("deliveries")
                and len(set(artifacts)) == len(artifacts) and len(set(evidence)) == len(evidence)
                and all(r.get("attempt_id") == aid and r.get("project_id") == pid for r in asset_rows)
                and all(r.get("attempt_id") == aid and r.get("task_id") == tid for r in evidence_rows)
                and {r.get("artifact_id") for r in evidence_rows} == set(artifacts)):
            stages["submission"] = step("RECORDED", "ARTIFACT_AND_EVIDENCE_RECORDS", artifacts[0])
        else:
            stages["submission"] = step("CONFLICT", "ARTIFACT_EVIDENCE_MISMATCH")
    rid = order.get("review_id")
    if not rid and stages["submission"]["status"] == "RECORDED":
        from .submission_originals import check
        status, reason = check(db, task, attempt, claim, asset_rows, evidence_rows,
                               budget if budget is not None else read_budget())
        stages["submission"] = step(status, reason, artifacts[0] if status == "RECORDED" else None)
    if rid:
        receipt = record(db, "host_reviews", rid)
        if historical_pass(receipt, aid, rid):
            result["historical_review_ref"] = rid
        review = record(db, "reviews", rid)
        if (rid != attempt.get("review_id") or review.get("attempt_id") != aid
                or set(review.get("evidence_refs") or []) != set(evidence)):
            stages["independent_review"] = step("CONFLICT", "REVIEW_MISMATCH")
        elif (review.get("reviewer_type") == "HOST_INDEPENDENT" and review.get("conclusion") == "PASSED"
              and not review.get("unverified") and task.get("status") == "DONE"
              and stages["submission"]["status"] == "RECORDED"):
            check = current_review(db, pid, aid, rid, artifacts, evidence, budget if budget is not None else read_budget(), receipt)
            stages["independent_review"] = check
            if check["status"] != "RECORDED":
                stages["submission"] = step(check["status"], check["reason"])
        else:
            stages["independent_review"] = step("UNVERIFIED", "NO_INDEPENDENT_PASS")
    return finish()


def project_trail(db, state, result, board, instance, focus=None):
    pid, work = state["project_id"], state["engineering"]
    iteration = _iteration_id(work)
    if "iteration" in work and not iteration:
        intent = step("UNVERIFIED", "ROUND_ID_UNAVAILABLE")
    else:
        goal = work.get("scope") if iteration else (state.get("input") or {}).get("goal")
        intent = step("RECORDED", "ROUND_INTENT", iteration or pid) if goal else step("MISSING", "NO_INTENT")
    scope = approval(state, result, instance)
    orders = board["orders"]
    if focus is not None:
        orders = [o for o in orders if o["task_id"] == focus]
        if not orders:
            raise HTTPException(404, "No matching order in this round")
    budget = read_budget(focused=focus is not None)
    rows = [order_trail(db, pid, work, o, state["bindings"][o["task_id"]], budget) for o in orders]
    return {"schema": 1, "project_id": pid, "iteration_id": iteration, "intent": intent, "approval": scope,
            "orders": rows, "owner_acceptance": step("UNVERIFIED", "NO_USER_ACCEPTANCE_SOURCE")}
