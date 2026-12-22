import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from services.control_plane.store import Store
from tests.test_deerflow_worker import bridge


@pytest.fixture
def timed_job(bridge, tmp_path):
    from packages.contracts.v2 import WorkOrder
    from scripts.master_deerflow_cancel_probe import claim
    worker, gateway, _, _, post = bridge
    order = WorkOrder.model_validate(claim(worker.kernel, tmp_path, model="fixture", dedicated_job=True))
    fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
    post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch", {**fence,"model_name":"fixture"})
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-job"
    job = post(prefix, {**fence,"job_id":str(uuid4())})
    run = worker.start(order)["run_id"]
    owner = {**fence,"job_id":job["job_id"],"run_id":run}
    post(prefix+"/live", {**owner,"root_pid":23,"root_member":True,"active":1,"total":1})
    deadline = post(prefix+"/deadline", {**owner,"limit_ms":1000})
    return worker, gateway, order, run, datetime.fromisoformat(deadline["deadline_at"])


@pytest.mark.parametrize("late_seconds", [0, 1])
def test_deadline_rejects_new_results_before_expiry_poll(timed_job, monkeypatch, late_seconds):
    from services.control_plane import host
    worker, gateway, order, run, cutoff = timed_job
    gateway.status = "success"
    monkeypatch.setattr(host, "now", lambda:cutoff+timedelta(seconds=late_seconds))
    post, rejected = worker.kernel.post, []
    def observed(path, *args, **kwargs):
        response = post(path, *args, **kwargs)
        if path == "/api/v2/host/results":
            rejected.append((response.status_code, response.json()))
        return response
    monkeypatch.setattr(worker.kernel, "post", observed)
    with pytest.raises(RuntimeError, match="^Kernel HTTP 409$"):
        worker.submit_receipt(order, run)
    assert rejected == [(409, {"detail":"dedicated execution deadline elapsed"})]
    db = Store()
    attempt = db.get("attempts", order.attempt_id)
    assert attempt["status"] == "RUNNING" and not attempt["dedicated_deadline"].get("expired_at")
    assert not db.list("host_results") and not db.list("artifacts")


def test_deadline_preserves_previously_saved_idempotent_result(timed_job, monkeypatch):
    from services.control_plane import host
    worker, gateway, order, run, cutoff = timed_job
    gateway.status = "success"
    monkeypatch.setattr(host, "now", lambda:cutoff-timedelta(milliseconds=1))
    saved = worker.submit_receipt(order, run)
    record, = Store().list("host_results")
    monkeypatch.setattr(host, "now", lambda:cutoff+timedelta(seconds=1))
    response = worker.kernel.post("/api/v2/host/results", json=record["result"])
    assert response.status_code == 201 and response.json() == saved
    changed = {**record["result"],"idempotency_key":"new-after-cutoff"}
    rejected = worker.kernel.post("/api/v2/host/results", json=changed)
    assert rejected.status_code == 409 and "deadline" in rejected.json()["detail"]
    assert len(Store().list("host_results")) == 1


def test_resource_finalize_requires_owned_job_and_completed_terminal(bridge):
    worker, gateway, order, grant, _ = bridge
    grant()
    run = worker.start(order)
    body = {**worker._run_owner(order, run["run_id"]), "job_id": str(uuid4()), "reason": "success",
            "active_after": 0, "total": 2, "port_closed": True, "ephemeral": "EMPTY",
            "lease": {"provider_shutdown": True, "runtime_observed": False, "owner_hash": None,
                      "was_bound": False, "binding_after": None}}
    path = f"/api/v1/attempts/{order.attempt_id}/deerflow-job/finalize"
    response = worker.kernel.post(path, json=body)
    assert response.status_code == 409
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"


def test_only_empty_owned_scratch_is_reclaimed(tmp_path):
    from adapters.executors.deerflow.lifecycle_observer import reclaim_empty_scratch
    att = str(uuid4())
    thread = tmp_path / "home/users/default/threads" / att
    for part in ("ceo-output-staging", "user-data/workspace", "user-data/outputs"):
        (thread / part).mkdir(parents=True)
    (thread / "user-data/outputs/work.md").write_text("retained", encoding="utf8")
    work = thread / "user-data/workspace/keep.txt"
    work.write_text("retain nonempty workspace", encoding="utf8")
    assert reclaim_empty_scratch(tmp_path / "home", att) == "PRESERVED_NONEMPTY"
    assert work.exists() and (thread / "user-data/outputs/work.md").exists()
    assert not (thread / "ceo-output-staging").exists()


def test_shared_grant_stays_active_and_missing_native_observation_is_unavailable(bridge, tmp_path):
    from packages.contracts.v2 import WorkOrder
    from scripts.master_deerflow_cancel_probe import claim
    worker, gateway, _, _, post = bridge
    db = Store()
    order = WorkOrder.model_validate(claim(worker.kernel, tmp_path, model="fixture", dedicated_job=True))
    fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
    post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch", {**fence, "model_name": "fixture"})
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-job"
    job = post(prefix, {**fence, "job_id": str(uuid4())})
    grant_id = job["grant_id"]
    run = worker.start(order)["run_id"]
    owner = {**fence, "job_id": job["job_id"], "run_id": run}
    post(prefix + "/live", {**owner, "root_pid": 23, "root_member": True, "active": 1, "total": 1})
    gateway.status = "error"
    submitted = worker.submit_receipt(order, run)
    assert submitted["status"] == "FAILED"
    db.insert("attempts", {"attempt_id": str(uuid4()), "status": "SUSPENDED", "deerflow_grant_id": grant_id})
    proof = {**owner, "reason": "error", "active_after": 0, "total": 1, "port_closed": True,
             "ephemeral": "EMPTY", "lease": {"runtime_observed": False, "provider_shutdown": True,
                                              "was_bound": False, "binding_after": None, "owner_hash": None}}
    assert worker.kernel.post(prefix + "/finalize", json={**proof, "reason": "upstream_timeout"}).status_code == 409
    result = post(prefix + "/finalize", proof)
    assert result["native_lease"] == "UNAVAILABLE" and result["grant_status"] == "RETAINED_SHARED"
    assert db.get("policy_grants", grant_id)["status"] == "ACTIVE"
    def closed(*args, **kwargs):
        raise ConnectionRefusedError("owned gateway has been finalized")
    gateway.get_run = closed
    assert worker.submit_receipt(order, run) == submitted


def test_file_workorder_finalization_preserves_output_and_reports_actual_lease():
    import os
    if os.name != "nt":
        from adapters.executors.deerflow.windows_job import WindowsJob
        import pytest
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    from scripts.master_deerflow_writer_probe import run_case
    sample = run_case("North", 3)
    receipt = sample["lifecycle_receipt"]
    assert receipt["native_lease"] == "UNAVAILABLE" and receipt["kernel_lease"] == "CLOSED"
    assert receipt["grant_status"] == "REVOKED" and receipt["process_zero"] and receipt["port_closed"]
    assert sample["same_receipt_after_gateway_closed"] and len(sample["outputs"]) == 2
    print(json.dumps(sample, ensure_ascii=False))


def test_official_dedicated_terminal_resources_for_three_outcomes():
    import os
    import subprocess
    import sys
    if os.name != "nt":
        from adapters.executors.deerflow.windows_job import WindowsJob
        import pytest
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    script = Path(__file__).resolve().parents[1] / "scripts/master_deerflow_lifecycle_probe.py"
    run = subprocess.run([sys.executable, "-B", str(script)], cwd=script.parents[1], timeout=160,
                         text=True, encoding="utf8", capture_output=True)
    assert run.returncode == 0, run.stderr[-1600:]
    result = json.loads(run.stdout.splitlines()[-1])
    print(json.dumps(result, ensure_ascii=False))
    assert [item["reason"] for item in result["cases"]] == ["success", "cancel", "deadline"]
    for item in result["cases"]:
        proof = item["receipt"]
        assert proof["process_zero"] and proof["port_closed"] and proof["grant_status"] == "REVOKED"
        assert proof["native_lease"] == "RELEASED" and proof["kernel_lease"] == "CLOSED"
        assert proof["ephemeral"] == "EMPTY" and item["repeat_same"] and item["evidence_retained"]
    assert result["cases"][-1]["gateway_status"] == "interrupted"
