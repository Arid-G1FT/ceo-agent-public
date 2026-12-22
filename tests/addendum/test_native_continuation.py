"""Isolated, real workbench reads and native root commands; no provider, real seats or owner prompts."""
from copy import copy
import importlib.util
import json
from pathlib import Path

from fastapi import HTTPException
import pytest

from services.control_plane.native_planning import command
from tests.addendum.test_native_execution import finish_manager, ready, state, take
from tests.addendum.test_owner_session import install
from tests.addendum.test_reviewed_dispatch import pilot


SCRIPTS = Path(__file__).resolve().parents[2] / "dsh-plugin/ceo-agent/scripts"


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import native_handoff
    spec = importlib.util.spec_from_file_location("continuation_helper", SCRIPTS / "ceo_agent.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return native_handoff, helper


def scope(ready, tmp_path, monkeypatch, tools):
    lib, helper = tools
    http = install(tmp_path, ready.instance)
    reads = []
    def read(port, path):
        assert port in (8000, 7100)
        reads.append((port, path))
        response = http.get(path, headers={"X-Workbench-View": "read"})
        assert response.status_code == 200, response.text
        return response.json()
    monkeypatch.setattr(lib, "_read", read)
    monkeypatch.setenv("CEO_AGENT_BASE_URL", "http://127.0.0.1:8000")
    def run(source):
        monkeypatch.setenv("CEO_AGENT_PLUGIN_SOURCE", source)
        args = helper.build_parser().parse_args(["host", "continuation-preview", "--payload",
                                                  json.dumps({"project_id": ready.pid})])
        return helper.execute(args)
    return run, reads


def probe(p, row, pid=None, tid=None):
    return command(p.team, {"op": "continuation_check", "ticket": tid or row["task_id"],
                            "answer": {"project_id": pid or p.pid, "snapshot": row["resume_ref"]}})


def test_two_adapters_resume_same_order_in_current_private_channel(ready, tmp_path, monkeypatch, tools):
    run, reads = scope(ready, tmp_path, monkeypatch, tools)
    cursor = ready.db.events(ready.pid)["latest_cursor"]
    first, second = run("codex-plugin"), run("dsh-plugin")
    assert first["adapter"] == "codex" and second["adapter"] == "dsh"
    assert first["status"] == second["status"] == "PREVIEW", (first, second)
    assert first["orders"] == second["orders"] and first["version"] == second["version"]
    row = next(r for r in second["orders"] if r["task_id"] == ready.first)
    assert row["resume_ref"] and first["approval"]["status"] == "RECORDED"
    assert second["provider_execution"] == "NOT_RUN" and second["write_authority"] == "NONE"
    assert second["owner_acceptance"]["status"] == "UNVERIFIED"
    raw = json.dumps(second)
    assert not any(k in raw for k in ("lease_id", "fencing_token", "provider_session_id", "storage_path",
                                       state(ready)["engineering"]["receipt"]["digest"], ready.team.root))
    assert len(reads) == 6
    checked = probe(ready, row)
    assert checked == probe(ready, row) and checked["status"] == "CURRENT_BINDING_VERIFIED"
    assert checked["context"]["approved_scope"] == state(ready)["engineering"]["scope"]
    assert not checked["write_performed"] and ready.db.events(ready.pid)["latest_cursor"] == cursor
    # Same original order is acted on through its existing native path, never by the reader.
    assert take(ready, "developer", {"action": "claim", "start": True})["phase"] == "RUNNING"
    assert len(ready.db.list("attempts")) == 1
    with pytest.raises(HTTPException):
        probe(ready, row)
    fresh = run("dsh-plugin")
    new = next(r for r in fresh["orders"] if r["task_id"] == ready.first)
    assert new["resume_ref"] != row["resume_ref"] and new["steps"]["start"]["status"] == "RECORDED"


@pytest.mark.parametrize("bad", ["task", "project", "channel", "unsettled", "uncertain_call", "changed_scope", "expired"])
def test_wrong_or_unsettled_binding_cannot_resume(ready, tmp_path, monkeypatch, tools, bad):
    run, _ = scope(ready, tmp_path, monkeypatch, tools)
    row = next(o for o in run("dsh-plugin")["orders"] if o["task_id"] == ready.first)
    if bad == "channel":
        other = copy(ready.team)
        other.launch_ref = "different-host-private-channel"
        ready.team = other
    elif bad in ("unsettled", "uncertain_call", "changed_scope", "expired"):
        current = state(ready)
        if bad == "unsettled":
            current["budget"]["reserved"] = 1
        elif bad == "uncertain_call":
            current["engineering"].setdefault("execution", []).append({"status": "RECONCILE"})
        elif bad == "changed_scope":
            current["engineering"]["scope"] += " Changed."
        else:
            current["spec"]["expires_at"] = "2020-01-01T00:00:00+00:00"
        with ready.db.transaction():
            ready.db.update("planning_cases", ready.pid, current)
    with pytest.raises(HTTPException):
        probe(ready, row, pid="different-project" if bad == "project" else None,
              tid=ready.last if bad == "task" else None)
    assert not ready.db.list("attempts") and not ready.called


@pytest.mark.parametrize("change", ["unavailable", "changed", "read_budget"])
def test_historical_acceptance_is_not_a_current_upstream_pass(ready, tmp_path, monkeypatch, tools, change):
    from services.control_plane import round_receipts
    finish_manager(ready)
    run, _ = scope(ready, tmp_path, monkeypatch, tools)
    original = run("codex-plugin")
    manager = next(o for o in original["orders"] if o["task_id"] == ready.first)
    assert manager["steps"]["independent_review"]["status"] == "RECORDED"
    worker = next(o for o in original["orders"] if o["task_id"] == ready.last)
    assert probe(ready, worker)["status"] == "CURRENT_BINDING_VERIFIED"
    artifact = ready.db.get("artifacts", manager["steps"]["submission"]["ref"])
    data = Path(artifact["storage_path"])
    saved_bytes = data.read_bytes()
    if change == "read_budget":
        monkeypatch.setattr(round_receipts, "read_budget", lambda focused=False: {"files": 0, "bytes": 0})
    elif change == "unavailable":
        data.rename(data.with_suffix(".offline"))
    else:
        data.write_text("changed synthetic submission", encoding="utf-8")
    cursor = ready.db.events(ready.pid)["latest_cursor"]
    checked = run("dsh-plugin")
    drift = next(o for o in checked["orders"] if o["task_id"] == ready.first)
    expected = "CONFLICT" if change == "changed" else "UNVERIFIED"
    for stage in ("submission", "independent_review"):
        assert drift["steps"][stage] == {"status": expected, "ref": None}
    assert not drift["resume_ref"] and "historical_review_ref" not in drift
    with pytest.raises(HTTPException) as error:
        probe(ready, worker)
    assert error.value.status_code == 409
    assert ready.db.events(ready.pid)["latest_cursor"] == cursor
    if change != "read_budget":
        if change == "unavailable":
            data.with_suffix(".offline").rename(data)
        else:
            data.write_bytes(saved_bytes)
        restored = next(o for o in run("codex-plugin")["orders"] if o["task_id"] == ready.first)
        assert restored["steps"]["submission"] == manager["steps"]["submission"]
        assert restored["steps"]["independent_review"] == manager["steps"]["independent_review"]
        assert probe(ready, worker)["status"] == "CURRENT_BINDING_VERIFIED"
        assert ready.db.events(ready.pid)["latest_cursor"] == cursor


@pytest.mark.parametrize("change", ["missing", "bytes", "evidence", "source_receipt", "legacy", "budget"])
def test_submitted_selected_order_rechecks_before_review(ready, tmp_path, monkeypatch, tools, change):
    from services.control_plane import round_receipts
    from tests.addendum.test_native_execution import submit
    take(ready, "developer", {"action":"claim", "start":True})
    take(ready, "developer", submit("scope"))
    run, _ = scope(ready, tmp_path, monkeypatch, tools)
    def first():
        return next(row for row in run("dsh-plugin")["orders"] if row["task_id"] == ready.first)
    row = first()
    assert row["steps"]["submission"]["status"] == "RECORDED" and probe(ready, row)["status"] == "CURRENT_BINDING_VERIFIED"
    attempt = ready.db.get("attempts", row["attempt_id"])
    art = ready.db.get("artifacts", attempt["artifact_ids"][0])
    path = Path(art["storage_path"])
    original = path.read_bytes()
    evidence = ready.db.get("evidence", attempt["evidence_ids"][0])
    order = ready.db.get("host_work_orders", row["attempt_id"])
    if change == "missing":
        path.rename(path.with_suffix(".offline"))
    elif change == "bytes":
        path.write_bytes(b"other synthetic bytes")
    elif change == "budget":
        monkeypatch.setattr(round_receipts, "read_budget", lambda focused=False: {"files": 0, "bytes": 0})
    elif change == "source_receipt":
        receipt = ready.db.get("host_results", order["submission_originals"]["result_id"])
        ready.db.update("host_results", receipt["result_id"], {"result": {**receipt["result"], "summary":"changed"}})
    elif change == "legacy":
        ready.db.update("host_work_orders", row["attempt_id"], {"submission_originals": None})
    else:
        ready.db.update("evidence", evidence["evidence_id"], {"statement":"changed evidence"})
    cursor = ready.db.events(ready.pid)["latest_cursor"]
    changed = first()
    assert changed["steps"]["claim"]["status"] == changed["steps"]["start"]["status"] == "RECORDED"
    expected = "UNVERIFIED" if change in ("missing", "budget", "legacy") else "CONFLICT"
    assert changed["steps"]["submission"] == {"status": expected, "ref": None}
    assert changed["steps"]["independent_review"]["status"] == "MISSING" and changed["resume_ref"] is None
    with pytest.raises(HTTPException):
        probe(ready, row)
    assert ready.db.events(ready.pid)["latest_cursor"] == cursor
    if change == "budget":
        return
    if change == "missing":
        path.with_suffix(".offline").rename(path)
    elif change == "bytes":
        path.write_bytes(original)
    elif change == "source_receipt":
        ready.db.update("host_results", receipt["result_id"], {"result":receipt["result"]})
    elif change == "legacy":
        ready.db.update("host_work_orders", row["attempt_id"], {"submission_originals":order["submission_originals"]})
    else:
        ready.db.update("evidence", evidence["evidence_id"], {"statement":evidence["statement"]})
    assert first()["steps"]["submission"]["status"] == "RECORDED"
    assert probe(ready, row)["status"] == "CURRENT_BINDING_VERIFIED"


@pytest.mark.parametrize("used,available", [(1998,True),(1999,False)])
def test_native_budget_limit_matches_original_next(ready, tmp_path, monkeypatch, tools, used, available):
    take(ready, "developer", {"action":"claim", "start":True}, used=used)
    run, _ = scope(ready, tmp_path, monkeypatch, tools)
    row = next(row for row in run("dsh-plugin")["orders"] if row["task_id"] == ready.first)
    cursor = ready.db.events(ready.pid)["latest_cursor"]
    if available:
        assert probe(ready,row)["status"] == "CURRENT_BINDING_VERIFIED"
    else:
        with pytest.raises(HTTPException, match="budget exhausted"):
            probe(ready,row)
        with pytest.raises(HTTPException, match="budget exhausted"):
            command(ready.team, {"op":"next"})
    assert ready.db.events(ready.pid)["latest_cursor"] == cursor


def test_when_reviewer_is_next_worker_budget_does_not_block(ready, tmp_path, monkeypatch, tools):
    from tests.addendum.test_native_execution import submit
    take(ready, "developer", {"action":"claim", "start":True}, used=998)
    take(ready, "developer", submit("check it"), used=1000)
    run, _ = scope(ready, tmp_path, monkeypatch, tools)
    row = next(row for row in run("codex-plugin")["orders"] if row["task_id"] == ready.first)
    assert probe(ready,row)["status"] == "CURRENT_BINDING_VERIFIED"
    assert take(ready, "judge", {"action":"review", "conclusion":"PASSED","reason":"ok"})["phase"] == "DONE"


def test_exhausted_reviewer_not_replaced_by_funded_worker(ready, tmp_path, monkeypatch, tools):
    from services.control_plane import native_execution, workbench_roles
    from tests.addendum.test_native_execution import submit
    take(ready,"developer",{"action":"claim","start":True})
    take(ready,"developer", submit("manager"))
    s = state(ready)
    manager = next(o for o in workbench_roles.board(ready.db,ready.pid,s["spec"]["lead"])["orders"]
                   if o["task_id"] == ready.first)
    _, remaining = native_execution._capacity(ready.db,s,manager,s["spec"]["reviewer"])
    assert take(ready,"judge",{"action":"review","conclusion":"PASSED","reason":"ok"},used=remaining-1)["phase"] == "DONE"
    assert take(ready,"worker",{"action":"claim","start":True})["phase"] == "RUNNING"
    take(ready,"worker",{"action":"files","write":[{"path":"site/report.txt","content":"example"}]})
    assert take(ready,"worker",submit("worker"))["phase"] == "SUBMITTED"
    run, _ = scope(ready,tmp_path,monkeypatch,tools)
    row = next(o for o in run("dsh-plugin")["orders"] if o["task_id"] == ready.last)
    calls, cursor = len(ready.called), ready.db.events(ready.pid)["latest_cursor"]
    for _ in range(2):
        with pytest.raises(HTTPException,match="budget exhausted"):
            probe(ready,row)
    with pytest.raises(HTTPException,match="budget exhausted"):
        command(ready.team, {"op":"next"})
    assert len(ready.called) == calls and ready.db.events(ready.pid)["latest_cursor"] == cursor


def test_unknown_host_or_old_service_cannot_claim_anything(tools):
    lib, _ = tools
    pid = "6743e6a1-0c1a-4ee6-a1cc-1185ace58229"
    def unexpected(*args):
        raise AssertionError("unsupported host must not make any connection")
    def missing(*args):
        return {}
    assert lib.preview({"project_id": pid}, "unknown", "http://127.0.0.1:8000", unexpected)["status"] == "UNKNOWN"
    assert lib.preview({"project_id": pid}, "codex-plugin", "http://127.0.0.1:8000", missing)["status"] == "UNKNOWN"
    with pytest.raises(ValueError):
        lib.preview({"project_id": pid, "identity": "bad"}, "dsh-plugin", "", unexpected)
