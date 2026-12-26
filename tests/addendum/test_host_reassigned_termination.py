import pytest


SUPERSEDED = "a superseded attempt cannot cancel the current work order"


def reassign(lab, previous_outcome="FAILED"):
    project = lab.project({"key": "sibling"}, {"key": "work"})
    task_id = project.tasks["work"]
    worker = lab.cap("worker")
    previous = lab.claim(task_id, worker)
    previous_id = previous["attempt_id"]
    if previous_outcome == "FAILED":
        lab.post("/results", {**lab.lease(previous), "attempt_id": previous_id,
                 "idempotency_key": "failed", "status": "FAILED", "summary": "first attempt failed",
                 "trace_id": "failed"}, 201)
    else:
        lab.review(lab.submit(previous), verdict="CHANGES_REQUESTED")
    assert lab.db.get("tasks", task_id)["status"] == "UNVERIFIED"
    current = lab.claim(task_id, worker, key="replacement")
    assert current["task_input"]["previous_attempt_id"] == previous_id
    return project, previous_id, current


def request_termination(lab, project_id):
    return lab.post("/api/v1/decisions", {"project_id": project_id, "decision_type": "TERMINATE",
                    "requested_action": {"type": "TERMINATE"}}, 201)["decision_id"]


@pytest.mark.parametrize("scope", ["task", "project"])
@pytest.mark.parametrize("previous_outcome", ["FAILED", "CHANGES_REQUESTED"])
def test_cancel_reassigned_host_task(lab, scope, previous_outcome):
    project, previous_id, current = reassign(lab, previous_outcome)
    task_id = project.tasks["work"]
    current_id = current["attempt_id"]
    previous = lab.db.get("attempts", previous_id)
    assert previous["status"] == ("FAILED" if previous_outcome == "FAILED" else "SUBMITTED")
    if previous_outcome == "CHANGES_REQUESTED":
        assert previous["review_id"]
    assert lab.post(f"/attempts/{previous_id}/cancel", {}, 409)["detail"] == SUPERSEDED
    assert lab.db.get("attempts", current_id)["status"] == "RUNNING"
    after = lab.db.events(project.id)["latest_cursor"]

    if scope == "project":
        decision_id = request_termination(lab, project.id)
        decision = lab.post(f"/api/v1/decisions/{decision_id}/approve", {}, 200)
        assert decision["outcome"]["status"] == "TERMINATED"
        assert lab.db.get("projects", project.id)["status"] == "CANCELLED"
        assert lab.db.get("tasks", project.tasks["sibling"])["status"] == "CANCELLED"
    else:
        lab.post(f"/api/v1/tasks/{task_id}/cancel", {}, 200)
        assert lab.db.get("projects", project.id)["status"] == "ACTIVE"
        assert lab.db.get("tasks", project.tasks["sibling"])["status"] == "READY"

    task = lab.db.get("tasks", task_id)
    assert task["status"] == "CANCELLED"
    assert task["attempt_ids"] == [previous_id, current_id]
    assert lab.db.get("attempts", previous_id) == previous
    cancelled = lab.db.get("attempts", current_id)
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["lease_expires_at"] is None
    assert cancelled["fencing_token"] != current["fencing_token"]
    events = lab.db.events(project.id, after=after)["items"]
    assert [event["payload"]["attempt_id"] for event in events
            if event["event_type"] == "HOST_CANCEL_REQUESTED"] == [current_id]
    lab.submit(current, status=409)
    assert lab.db.get("attempts", current_id) == cancelled
    assert not lab.db.list("artifacts", "attempt_id", current_id)


@pytest.mark.parametrize("conflict", ["running", "unreviewed", "foreign"])
def test_termination_rolls_back_for_conflicting_host_history(lab, conflict):
    project, previous_id, current = reassign(lab)
    if conflict == "foreign":
        lab.db.update("attempts", previous_id, {"task_id": project.tasks["sibling"]})
        expected_detail = "attempt does not belong to the task"
    else:
        status = "RUNNING" if conflict == "running" else "SUBMITTED"
        lab.db.update("attempts", previous_id, {"status": status})
        expected_detail = SUPERSEDED
    decision_id = request_termination(lab, project.id)
    task_ids = [project.tasks["sibling"], project.tasks["work"]]
    tasks = lab.db.list("tasks", "project_id", project.id)
    assert [task["task_id"] for task in tasks] == task_ids
    assert [task["status"] for task in tasks] == ["READY", "IN_PROGRESS"]
    events = lab.db.events(project.id)

    assert lab.post(f"/api/v1/decisions/{decision_id}/approve", {}, 409)["detail"] == expected_detail

    assert lab.db.list("tasks", "project_id", project.id) == tasks
    assert lab.db.get("projects", project.id)["status"] == "ACTIVE"
    assert lab.db.get("attempts", current["attempt_id"])["status"] == "RUNNING"
    assert lab.db.get("decisions", decision_id)["status"] == "PENDING"
    assert not lab.db.list("grants", "decision_id", decision_id)
    assert lab.db.events(project.id) == events
