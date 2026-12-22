"""Read-only evidence for the current round, never a grant or a dispatch decision."""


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
    except HTTPException as exc:
        if exc.status_code == 413:
            # Preflight may have rejected without reading. Do not assign an
            # unverified result to any remaining bytes in this polling pass.
            budget["bytes"] = 0
            return step("UNVERIFIED", "VERIFICATION_BUDGET")
        if exc.detail == "accepted evidence no longer covers the submission":
            return step("CONFLICT", "REVIEWED_EVIDENCE_CHANGED")
        if exc.detail in ("artifact digest mismatch", "file or owner differs from host submission", "accepted original is missing"):
            if exc.detail == "artifact digest mismatch":
                budget["bytes"] = 0  # full read failed; exact cost is not available
            return step("CONFLICT", "ORIGINAL_CHANGED_OR_UNAVAILABLE")
        return step("UNVERIFIED", "REVIEW_NO_LONGER_VERIFIABLE")
    except (OSError, KeyError, ValueError):
        budget["bytes"] = 0  # bound even a partially failed read
        return step("UNVERIFIED", "ORIGINAL_CHANGED_OR_UNAVAILABLE")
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


def approval(state, result, instance):
    work = state["engineering"]
    receipt = work.get("receipt") or {}
    if not receipt:
        return step("MISSING", "NO_SCOPE_RECEIPT")
    decision = receipt.get("decision")
    if not (receipt.get("digest") and decision and receipt.get("project_id") == state["project_id"]
            and receipt.get("instance") == instance and receipt.get("action") == "approve"
            and receipt.get("verified_at") and receipt.get("scope") == work.get("scope")
            and (receipt.get("iteration") or {}).get("id") == (work.get("iteration") or {}).get("id")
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
    iteration = (work.get("iteration") or {}).get("id")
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
