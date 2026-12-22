import hashlib
import json
from pathlib import Path
from urllib.parse import unquote

import pytest
from test_deerflow_worker import bridge
from services.control_plane.store import Store


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prepare(bridge, monkeypatch, *, v1=False, approved=True, broad=False, preceding=False):
    worker, gateway, base, _, post = bridge
    names = ["报告.md", "totals.csv"]
    files = {"报告.md": "# 合成报告\r\n".encode(), "totals.csv": b"name,total\nalpha,3\n"}
    project = post("/api/v1/projects", {"title": "Synthetic file test", "goal": "file delivery"})
    pid = project["project_id"]
    spec = {"title": "Write files", "description": "Prepare a report.", "deerflow_output_files": names}
    if v1:
        plan = post(f"/api/v1/projects/{pid}/plan", {"tasks": [{**spec, "permissions": ["deerflow"]}]})
    else:
        plan = post(f"/api/v2/host/projects/{pid}/plan", {
            "nodes": [{"key": "a", "title": "writer", "mission": "write", "profile": "workflow_worker",
                       "reason": "verify", "permissions": ["deerflow"]}],
            "tasks": [{**spec, "key": "task", "node": "a"}]})
    task, = plan["tasks"]
    assert task["deerflow_output_files"] == names
    capability = Store().get("attempts", base.attempt_id)["capability_id"]
    order = worker.claim(task["task_id"], {"identity": base.identity.model_dump(), "capability_id": capability,
                                           "idempotency_key": "file-test"})
    assert order.task_input["deerflow_output_files"] == names
    params = {"model_name": "fixture", "prompt_sha256": sha(spec["description"].encode())}
    if approved:
        params["deerflow_output_files"] = names
    action = {"capability": "deerflow", "actions": ["run"], "resource_path": "deerflow" if broad else "deerflow/" + task["task_id"], "params": params}
    def allow(request):
        decision = post("/api/v1/decisions", {"project_id": pid, "requested_action": request})
        post(f"/api/v1/decisions/{decision['decision_id']}/approve", {})
        return post("/api/v1/permissions/grants", {"decision_id": decision["decision_id"], "node_id": task["node_id"]})
    if preceding:
        allow({**action, "params": {**params, "deerflow_output_files": ["other.md"]}})
    grant = allow(action)
    root = "/mnt/user-data/outputs/"
    paths = [root + n for n in names]
    delivery = {"satisfied": True, "matched_paths": paths, "verification": {"source": "outputs_changed"}}
    event = {"thread_id": order.attempt_id, "run_id": gateway.run_id, "seq": 8, "event_type": "run.delivery",
             "content": delivery, "content_sha256": sha(json.dumps(delivery, ensure_ascii=False).encode())}
    snapshot = {"available": True, "version": 1, "summary": {"truncated": False}, "files": [
        {"path": root + name, "root": "outputs", "status": "created", "size_after": len(raw),
         "sha256_after": sha(raw), "binary": False, "sensitive": False, "symlink": False} for name, raw in files.items()]}
    old = gateway._request
    reads = []

    def request(method, path, **kwargs):
        if "event_types=run.delivery" in path:
            assert path.startswith(f"/api/threads/{order.attempt_id}/runs/{gateway.run_id}/")
            return [event]
        if path.endswith("/workspace-changes?include_diff=false"):
            assert path.startswith(f"/api/threads/{order.attempt_id}/runs/{gateway.run_id}/")
            return snapshot
        if "/artifacts/" in path:
            assert path.startswith(f"/api/threads/{order.attempt_id}/artifacts/mnt/user-data/outputs/")
            name = unquote(path.split("/")[-1].split("?")[0])
            reads.append(name)
            return files[name]
        return old(method, path, **kwargs)
    monkeypatch.setattr(gateway, "_request", request)
    return worker, gateway, order, grant, files, event, snapshot, reads


@pytest.mark.parametrize("v1", [False, True])
def test_owned_files_match_exact_grant_and_retry_after_source_disappears(bridge, monkeypatch, v1):
    w, g, o, grant, files, event, snapshot, reads = prepare(bridge, monkeypatch, v1=v1)
    w.start(o)
    g.status = "success"
    forged = o.model_copy(update={"task_input": {**o.task_input, "deerflow_output_files": ["private.md"]}})
    result = w.submit_receipt(forged, g.run_id)
    db = Store()
    arts = [db.get("artifacts", i) for i in result["artifact_ids"]]
    assert [a["name"] for a in arts] == ["deerflow-run.json", *files]
    for a in arts[1:]:
        assert Path(a["storage_path"]).read_bytes() == files[a["name"]]
        assert a["sha256"] == sha(files[a["name"]]) and a["attempt_id"] == o.attempt_id
    assert {db.get("evidence", i)["artifact_id"] for i in result["evidence_ids"]} == set(result["artifact_ids"])
    assert reads == list(files)
    files.clear()
    monkeypatch.setattr(g, "get_run", lambda *args: pytest.fail("duplicate receipt contacted the external gateway"))
    assert w.submit_receipt(o, g.run_id) == result
    assert len(reads) == 2


def test_grant_without_declared_file_names_cannot_dispatch(bridge, monkeypatch):
    w, g, o, *_ = prepare(bridge, monkeypatch, approved=False)
    with pytest.raises(PermissionError):
        w.start(o)
    assert not g.calls


def test_file_dispatch_requires_exact_resource(bridge, monkeypatch):
    w, g, o, *_ = prepare(bridge, monkeypatch, broad=True)
    with pytest.raises(PermissionError):
        w.start(o)
    assert not g.calls


def test_exact_file_grant_can_follow_an_unrelated_grant_on_the_same_node(bridge, monkeypatch):
    w, g, o, grant, *_ = prepare(bridge, monkeypatch, preceding=True)
    w.start(o)
    assert Store().get("attempts", o.attempt_id)["deerflow_grant_id"] == grant["grant_id"]


def test_kernel_result_cannot_sneak_files_in_a_failed_or_undispatched_work_order(bridge, monkeypatch):
    w, g, o, *_ = prepare(bridge, monkeypatch)
    body = {**o.model_dump(mode="json", include={"attempt_id", "identity", "lease_id", "fencing_token"}),
            "idempotency_key": "unauthorized-files", "trace_id": g.run_id, "status": "SUBMITTED", "summary": "fixture",
            "artifacts": [{"name": "other.md", "content": "unapproved"}],
            "evidence": [{"artifact_index": 0, "statement": "synthetic"}]}
    assert w.kernel.post("/api/v2/host/results", json=body).status_code in {403, 409, 422}
    w.start(o)
    assert w.kernel.post("/api/v2/host/results", json={**body, "status": "FAILED"}).status_code == 422
    assert not Store().list("artifacts", "attempt_id", o.attempt_id)


@pytest.mark.parametrize("bad", ["foreign_run", "unpresented", "symlink", "sensitive", "size", "digest", "utf8",
                                 "expired", "revoked"])
def test_failed_validation_never_submits_partial_files(bridge, monkeypatch, bad):
    w, g, o, grant, files, event, snapshot, reads = prepare(bridge, monkeypatch)
    w.start(o)
    row = snapshot["files"][0]
    if bad == "foreign_run":
        event["run_id"] = o.attempt_id
    elif bad == "unpresented":
        event["content"]["matched_paths"].pop()
        event["content_sha256"] = sha(json.dumps(event["content"], ensure_ascii=False).encode())
    elif bad == "size":
        row["size_after"] += 1
    elif bad == "digest":
        row["sha256_after"] = "f" * 64
    elif bad == "utf8":
        files["报告.md"] = b"\xff"
        row.update(size_after=1, sha256_after=sha(b"\xff"))
    elif bad == "revoked":
        Store().update("policy_grants", grant["grant_id"], {"status": "REVOKED"})
    elif bad == "expired":
        Store().update("policy_grants", grant["grant_id"], {"expires_at": "2000-01-01T00:00:00Z"})
    else:
        row[bad] = True
    g.status = "success"
    with pytest.raises((ValueError, PermissionError, RuntimeError)):
        w.submit_receipt(o, g.run_id)
    assert Store().get("attempts", o.attempt_id)["status"] == "RUNNING"
    assert Store().list("artifacts", "attempt_id", o.attempt_id) == []
    if bad in ("foreign_run", "unpresented", "symlink", "sensitive", "expired", "revoked"):
        assert reads == []


@pytest.mark.parametrize("name", ["../secret.md", "/workspace/file.md", "logs%2fdata.txt", "x\\data.csv", ".env", "deerflow-run.json"])
def test_plan_rejects_nonplain_or_reserved_names(bridge, name):
    w, _, _, _, post = bridge
    p = post("/api/v1/projects", {"title": "Synthetic", "goal": "reject"})
    result = w.kernel.post(f"/api/v1/projects/{p['project_id']}/plan", json={
        "tasks": [{"title": "task", "description": "synthetic", "deerflow_output_files": [name]}]})
    assert result.status_code == 422


def test_scaled_down_file_plan_preserves_only_common_deerflow_authority(bridge):
    w, _, _, _, post = bridge
    for agree in (True, False):
        project = post("/api/v1/projects", {"title": "Merge report inputs", "goal": "synthetic"})
        specs = [{"title": "Brief", "permissions": ["deerflow"], "deerflow_output_files": ["brief.md"]},
                 {"title": "Totals", "permissions": ["deerflow"] if agree else [], "deerflow_output_files": ["sales.csv"]}]
        response = w.kernel.post(f"/api/v1/projects/{project['project_id']}/plan",
                                 json={"scale_down_no_benefit": True, "tasks": specs})
        if agree:
            assert response.status_code == 201
            assert response.json()["contracts"][0]["permissions"] == ["deerflow"]
            assert response.json()["tasks"][0]["deerflow_output_files"] == ["brief.md", "sales.csv"]
        else:
            assert response.status_code == 422
