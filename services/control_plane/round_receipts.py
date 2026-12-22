"""Read-only evidence for the current round, never a grant or a dispatch decision."""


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


def order_trail(db, pid, work, order, binding):
    tid, aid = order["task_id"], order.get("attempt_id")
    stages = {key: step("MISSING", reason) for key, reason in (
        ("dispatch", "NO_BOUND_ORDER"), ("claim", "NO_CLAIM"), ("start", "NO_START_RECEIPT"),
        ("submission", "NO_SUBMISSION"), ("independent_review", "NO_INDEPENDENT_REVIEW"))}
    result = {"task_id": tid, "attempt_id": aid, "steps": stages}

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
    if rid:
        review = record(db, "reviews", rid)
        if (rid != attempt.get("review_id") or review.get("attempt_id") != aid
                or set(review.get("evidence_refs") or []) != set(evidence)):
            stages["independent_review"] = step("CONFLICT", "REVIEW_MISMATCH")
        elif (review.get("reviewer_type") == "HOST_INDEPENDENT" and review.get("conclusion") == "PASSED"
              and not review.get("unverified") and task.get("status") == "DONE"
              and stages["submission"]["status"] == "RECORDED"):
            stages["independent_review"] = step("RECORDED", "INDEPENDENT_PASS", rid)
        else:
            stages["independent_review"] = step("UNVERIFIED", "NO_INDEPENDENT_PASS")
    return finish()


def project_trail(db, state, result, board, instance):
    pid, work = state["project_id"], state["engineering"]
    iteration = (work.get("iteration") or {}).get("id")
    goal = work.get("scope") if iteration else (state.get("input") or {}).get("goal")
    intent = step("RECORDED", "ROUND_INTENT", iteration or pid) if goal else step("MISSING", "NO_INTENT")
    scope = approval(state, result, instance)
    rows = [order_trail(db, pid, work, o, state["bindings"][o["task_id"]]) for o in board["orders"]]
    return {"schema": 1, "project_id": pid, "iteration_id": iteration, "intent": intent, "approval": scope,
            "orders": rows, "owner_acceptance": step("UNVERIFIED", "NO_USER_ACCEPTANCE_SOURCE")}
