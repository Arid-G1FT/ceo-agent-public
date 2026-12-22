import hashlib
import json

import pytest

from services.control_plane.store import Store
from tests.test_deerflow_worker import bridge


def sha(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


@pytest.mark.parametrize("v1", [False, True])
def test_explicit_manifest_is_pinned_at_claim_and_covered_before_model_send(bridge, v1):
    worker, gateway, base, _, post = bridge
    db = Store()
    project = post("/api/v1/projects", {"title": "outside projection", "goal": "PRIVATE_SIBLING_GOAL",
                    "constraints": ["Local observation only."]})
    task_spec = {"title": "Check sample", "description": "Read synthetic sample.", "deerflow_context": "work-order/v1"}
    path = f"/api/v1/projects/{project['project_id']}/plan"
    if v1:
        plan = post(path, {"tasks": [{**task_spec, "permissions": ["deerflow"]}]})
    else:
        plan = post(f"/api/v2/host/projects/{project['project_id']}/plan", {"nodes": [{"key": "a", "title": "reader",
            "mission": "Read one sample", "reason": "audit", "profile": "workflow_worker", "permissions": ["deerflow"],
            "non_goals": ["Sending data"], "acceptance": ["Return one checked figure"]}],
            "tasks": [{"key": "t", "node": "a", **task_spec}]})
    task, = plan["tasks"]
    assert task["deerflow_context"] == "work-order/v1"
    order = worker.claim(task["task_id"], {"identity": base.identity.model_dump(), "idempotency_key": "projection",
              "capability_id": db.get("attempts", base.attempt_id)["capability_id"]})
    frozen = order.task_input["deerflow_context"]
    snapshot = frozen["snapshot"]
    assert snapshot["responsibility"]["acceptance_criteria"] == order.responsibility["acceptance_criteria"]
    assert snapshot["authority"]["resource"] == "deerflow/" + order.task_id
    assert snapshot["output_schema"] == order.output_schema and snapshot["upstream"] == []
    assert snapshot["project_id"] == order.project_id and snapshot["attempt_id"] == order.attempt_id
    assert "PRIVATE_SIBLING_GOAL" not in json.dumps(snapshot)
    params = {"model_name": "fixture", "prompt_sha256": sha(task_spec["description"])}
    def approve(params):
        action = {"capability": "deerflow", "resource_path": "deerflow/" + order.task_id, "actions": ["run"],
                  "params": params}
        d = post("/api/v1/decisions", {"project_id": order.project_id, "requested_action": action})
        post(f"/api/v1/decisions/{d['decision_id']}/approve", {})
        return post("/api/v1/permissions/grants", {"decision_id": d["decision_id"], "node_id": order.node_id})
    approve(params)
    with pytest.raises(PermissionError):
        worker.start(order)
    assert gateway.calls == []
    approved = approve({**params, "deerflow_context_sha256": frozen["sha256"], "deerflow_context_version": "work-order/v1"})
    approved_order = order.model_copy(update={"task_input": {"description": "IMPOSTOR"}})
    worker.start(approved_order)
    actual = gateway.calls[-1][2]
    assert all(x in actual for x in (frozen["sha256"], approved["grant_id"], order.output_schema, order.attempt_id))
    assert "IMPOSTOR" not in actual and order.fencing_token not in actual and order.lease_id not in actual
    assert not any(x in actual for x in ("PRIVATE_SIBLING_GOAL", "provider_session_id", "storage_path"))
    binding = db.get("attempts", order.attempt_id)
    assert binding["deerflow_context_sha256"] == frozen["sha256"] and binding["deerflow_input_sha256"] == sha(actual)
    worker.start(order)
    assert gateway.calls[-1][2] == actual


def test_v1_rejects_scaling_down_mixed_context_disclosure(bridge):
    worker, _, _, _, post = bridge
    p = post("/api/v1/projects", {"title": "probe", "goal": "local fixture"})
    body = {"scale_down_no_benefit": True, "tasks": [
        {"title": "selected", "permissions": ["deerflow"], "deerflow_context": "work-order/v1"},
        {"title": "other", "permissions": []}]}
    assert worker.kernel.post(f"/api/v1/projects/{p['project_id']}/plan", json=body).status_code == 422


def test_upstream_excerpt_is_frozen_and_excludes_raw_files(bridge, tmp_path):
    from scripts.master_deerflow_manifest_probe import RAW_CANARY, SUMMARY, fixture_plan
    worker, _, _, _, _ = bridge
    order, claim = fixture_plan(worker.kernel, tmp_path, "SCOPE_0000000000000001")
    frozen = order["task_input"]["deerflow_context"]
    source, = frozen["snapshot"]["upstream"]
    excerpt = source["evidence_excerpt"]
    assert (excerpt["text"], excerpt["statement_sha256"], excerpt["truncated"]) == (SUMMARY, sha(SUMMARY), False)
    assert source["artifacts"][0]["sha256"] == sha(RAW_CANARY)
    assert RAW_CANARY not in json.dumps(frozen) and "storage_path" not in json.dumps(frozen)
    Store().update("evidence", excerpt["evidence_id"], {"statement": "LATER_UNAPPROVED_CHANGE"})
    again = worker.claim(order["task_id"], claim)
    assert again.task_input["deerflow_context"] == frozen


def test_restricted_or_excessive_work_order_data_cannot_be_frozen(bridge):
    from packages.contracts.deerflow_context import freeze_context
    _, _, original, _, _ = bridge
    order = original.model_dump(mode="json")
    cap = Store().get("host_capabilities", Store().get("attempts", original.attempt_id)["capability_id"])["declaration"]
    for value in ("token=synthetic-only", "x" * 66000):
        with pytest.raises(ValueError, match="restricted data"):
            freeze_context({**order, "task_input": {**order["task_input"], "constraints": [value]}}, cap, [])
