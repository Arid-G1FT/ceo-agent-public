import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from adapters.executors.deerflow.output_writer import write_bound_output
from tests.test_deerflow_worker import bridge


def setup_binding(tmp_path, monkeypatch):
    att = str(uuid4())
    home = tmp_path / "home"
    home.mkdir()
    root = home / "users" / "default" / "threads" / att / "user-data" / "outputs"
    policy = {"attempt_id": att, "grant_id": str(uuid4()), "root": str(root),
              "files": {"brief.md": {"content_type": "text/markdown", "max_bytes": 20},
                        "sales.csv": {"content_type": "text/csv", "max_bytes": 30}}}
    monkeypatch.setenv("DEER_FLOW_HOME", str(home))
    monkeypatch.setenv("CEO_AGENT_DEERFLOW_OUTPUT_POLICY", json.dumps(policy))
    return root, att


def test_scoped_writer_accepts_utf8_and_idempotent_concurrent_replay(tmp_path, monkeypatch):
    root, att = setup_binding(tmp_path, monkeypatch)
    def write(_):
        return write_bound_output(att, str(root), "brief.md", "周报\r\n")
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(write, range(8)))
    assert all(r == receipts[0] for r in receipts)
    assert receipts[0]["bytes"] == 8 and (root / "brief.md").read_bytes() == "周报\r\n".encode()
    assert write_bound_output(att, str(root), "sales.csv", "city,units\r\nNorth,3\r\n")["content_type"] == "text/csv"
    with pytest.raises(ValueError, match="different"):
        write_bound_output(att, str(root), "brief.md", "changed")
    assert (root / "brief.md").read_bytes() == "周报\r\n".encode()


@pytest.mark.parametrize("name,content", [("../other.md", "x"), ("extra.md", "x"), ("BRIEF.md", "x"),
    ("brief.md", "数据" * 4), ("brief.md", ""), ("brief.md", "a\x00b"),
    ("brief.md", "token=synthetic"), ("sales.csv", 'x,"unfinished')])
def test_invalid_output_rejected_without_publishing(tmp_path, monkeypatch, name, content):
    root, att = setup_binding(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        write_bound_output(att, str(root), name, content)
    assert not root.exists() or list(root.iterdir()) == []


def test_absent_policy_foreign_thread_or_workspace_fail_closed(tmp_path, monkeypatch):
    root, att = setup_binding(tmp_path, monkeypatch)
    for thread, path in ((str(uuid4()), root), (att, tmp_path)):
        with pytest.raises(ValueError):
            write_bound_output(thread, str(path), "brief.md", "x")
    monkeypatch.delenv("CEO_AGENT_DEERFLOW_OUTPUT_POLICY")
    with pytest.raises(ValueError):
        write_bound_output(att, str(root), "brief.md", "x")
    assert not root.exists()


def test_worker_refuses_unbound_or_different_gateway_before_model_request(bridge, monkeypatch):
    from packages.contracts.deerflow_context import digest
    from scripts.master_deerflow_manifest_probe import grant
    from services.control_plane.store import Store
    worker, gateway, base, _, post = bridge
    p = post("/api/v1/projects", {"title": "writer", "goal": "local output"})
    task, = post(f"/api/v1/projects/{p['project_id']}/plan", {"tasks": [{"title": "write", "description": "one brief",
        "permissions": ["deerflow"], "deerflow_output_files": ["brief.md"], "deerflow_context": "work-order/v1",
        "deerflow_output_limits": {"brief.md": 16}}]})["tasks"]
    order = worker.claim(task["task_id"], {"identity": base.identity.model_dump(), "idempotency_key": "writer",
              "capability_id": Store().get("attempts", base.attempt_id)["capability_id"]})
    request = {"model_name": "fixture", "prompt_sha256": digest("one brief"), "deerflow_output_files": ["brief.md"],
               "deerflow_context_version": "work-order/v1", "deerflow_context_sha256": order.task_input["deerflow_context"]["sha256"],
               "deerflow_output_limits": {"brief.md": 16}}
    gid = grant(worker.kernel, order.model_dump(mode="json"), "run", request)
    with pytest.raises(PermissionError, match="dedicated"):
        worker.start(order)
    job = {"job_id": str(uuid4()), "grant_id": gid, "scope": "dedicated_windows_gateway_process_tree"}
    Store().update("attempts", order.attempt_id, {"deerflow_job": job})
    monkeypatch.setattr(gateway, "writer_binding", lambda att: {"job_id": str(uuid4())}, raising=False)
    with pytest.raises(PermissionError, match="dedicated"):
        worker.start(order)
    assert gateway.calls == []
