"""Exercise future progress-run entrypoint lifecycle calls without a model connection."""
from contextlib import nullcontext
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from scripts import master_deerflow_progress as progress


@pytest.mark.parametrize(("outcome", "reason"), [
    ("success", "success"), ("deadline", "deadline"), ("timeout", "upstream_timeout"), ("error", "error"),
    ("interrupted", "cancel"),
])
def test_progress_entry_closes_the_owned_job_after_last_gateway_read(tmp_path, monkeypatch, outcome, reason):
    monkeypatch.setattr(progress, "ROOT", tmp_path)
    directory = tmp_path / ".tools/deerflow-progress-offline"
    directory.mkdir(parents=True)
    (directory / "config.yaml").write_bytes(b"{}")
    (directory / "dispatch.json").write_text(json.dumps({
        "config_sha256": hashlib.sha256(b"{}").hexdigest(), "claim": {}, "task_id": "t"}), "utf8")
    task = {"description": progress.TASK, "deerflow_output_files": progress.NAMES, "deerflow_output_limits": progress.LIMITS,
            "deerflow_context": {"sha256": "a" * 64}}
    order = {"task_input": task, "attempt_id": "a", "project_id": "p", "task_id": "t", "node_id": "n"}
    result = {"status": "success" if outcome == "success" else outcome, "run_id": "r"}
    timeline = []
    owner, worker, threads = Mock(), Mock(), Mock()
    owner.job.job_id = "j"
    def final(worker_arg, run, *, reason):
        assert worker_arg is worker and run == "r"
        timeline.append("finalize-" + reason)
        return {"native_lease": "UNAVAILABLE", "process_zero": True}
    owner.finalize.side_effect = final
    owner.expire_deadline.side_effect = lambda *args: timeline.append("expire")
    worker.start.return_value = {"run_id": "r"}
    worker.poll.side_effect = lambda *args: result
    worker.cancel.side_effect = lambda *args: timeline.append("cancel")
    def submit(*args):
        timeline.append("submit")
        return {"status": "SUBMITTED" if outcome == "success" else "FAILED", "artifact_ids": [], "evidence_ids": []}
    worker.submit_receipt.side_effect = submit
    threads.get_run.side_effect = lambda *args: timeline.append("read") or result
    monkeypatch.setattr(progress, "DedicatedGatewayJob", lambda *a: nullcontext(owner))
    monkeypatch.setattr(progress, "kernel_api", lambda *a: nullcontext(Mock()))
    monkeypatch.setattr(progress, "post", Mock(side_effect=[order, {"decision_id": "d"}, {}, {"grant_id": "g"}]))
    monkeypatch.setattr(progress, "configure_child", lambda *a: None)
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "80")
    monkeypatch.setenv("CEO_PROGRESS_WIRE_SHA256", "test")
    monkeypatch.setattr(progress, "dispatch_prompt", lambda *a: "offline")
    monkeypatch.setattr(progress, "ready_port", lambda *a: 5000)
    monkeypatch.setattr(progress, "DeerFlowThreads", lambda *a: threads)
    monkeypatch.setattr(progress, "DeerFlowWorker", lambda *a: worker)
    monkeypatch.setattr(progress, "collect_outputs", lambda *a: [({"name": n, "content": n}, "") for n in progress.NAMES])
    monkeypatch.setattr(progress, "validate_outputs", lambda *a: None)
    monkeypatch.setattr(progress, "live_limits", lambda: {"CEO_AGENT_MAX_REQUESTS": "80", "CEO_AGENT_MAX_TOKENS": "120000"})
    monkeypatch.setattr(progress, "totals", lambda: {"tokens": 0, "requests": 0, "reserved_tokens": 0, "pending": 0})
    monkeypatch.setattr(progress, "reconcile_run", lambda *a: {"total_tokens": 0})
    (tmp_path / "data").mkdir()
    (tmp_path / "data/real-usage-ledger.json").write_text('{"records":[]}', "utf8")
    (directory / "home").mkdir()
    (directory / "home/outbound-public.jsonl").write_bytes(b"")
    if outcome == "deadline":
        monkeypatch.setattr(progress, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 301])))
    if outcome == "success":
        progress.execute(directory)
        assert timeline == ["read", "submit", "submit", "finalize-success"]
        proof = json.loads((directory / "verified.json").read_text("utf8"))
        assert proof["lifecycle"]["native_lease"] == "UNAVAILABLE"
    else:
        with pytest.raises((RuntimeError, TimeoutError)):
            progress.execute(directory)
        assert timeline[-1] == "finalize-" + reason
        assert timeline[0] == ("expire" if reason == "deadline" else "cancel" if reason == "cancel" else "submit")
    owner.start.assert_called_once_with(progress.BACKEND, directory / "job-port", None, observe_resources=True)
    owner.arm_deadline.assert_called_once_with("r", 300_000)
