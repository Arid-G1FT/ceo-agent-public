"""Synthetic control checks only. No real user prompt, credentials or production evidence."""
from copy import deepcopy
from datetime import timedelta

from fastapi import HTTPException
import pytest

from packages.contracts.schemas import now
from services.control_plane import governance, planning
from services.control_plane.host_common import fingerprint
from services.control_plane.local_workbench import identify
from services.control_plane.planning import delivery, engineering
from tests.addendum.plan_case import Pilot

BUILD = "a" * 40


@pytest.fixture
def pilot(lab, monkeypatch):
    from services.control_plane import local_workbench
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", BUILD, raising=False)
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, target=1, experts=[], roundtable=False)
    p.db = lab.db
    p.instance = identify(p.db)
    p.spec["executors"] = [p.ids["developer"], p.ids["worker"]]
    p.pid = engineering.register(p.db, key="new", goal="Prepare an offline workbench")["project_id"]
    engineering.revise(p.db, p.pid, 1, "Build offline. No release or external access.")
    return p


def begin(p):
    return engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)


def prepare(p, **changes):
    begin(p)
    p.do("BASELINE", p.base)
    p.do("TRIAGE", p.triage())
    reply = p.proposal(("developer", "worker"))
    plan = reply["plan"]
    manager, worker = plan["nodes"]
    root = {**manager, "key": "root", "profile": "router", "permissions": ["text", "files"]}
    plan["nodes"].insert(0, root)
    manager.update(profile="project_manager", parent="root", permissions=["text", "files"])
    worker.update(parent=manager["key"], permissions=["text", "files"])
    plan["tasks"][1]["charter"].update(harness="codex", tools=["text", "files"], write=["site"],
        require=["native_files", "native_tools", "native_network"], **changes)
    return reply


def reviewed(p, proofs=True):
    p.do("PROPOSE", prepare(p))
    assert p.review_plan()["accepted"]
    if proofs:
        governance.attest(p.db, p.ids["worker"], {k: fingerprint(k) for k in
            ("native_files", "native_tools", "native_network")}, now() + timedelta(hours=1), BUILD)
    return p.db.get("planning_cases", p.pid)["decision"]


def view(p):
    from services.control_plane import workbench_owner
    return workbench_owner.preview(p.db, p.pid, BUILD, p.instance)


def approve(p, shown, action="approve", reason=""):
    from services.control_plane import workbench_owner
    command = workbench_owner.Action(action=action, digest=shown["digest"], reason=reason)
    return workbench_owner.decide(p.db, p.pid, BUILD, p.instance, command)


def verified(monkeypatch, call):
    from services.control_plane import workbench_owner
    monkeypatch.setattr(workbench_owner, "verify_owner", call)


def test_only_the_lead_can_begin_and_no_execution_during_review(pilot):
    p = pilot
    with pytest.raises(HTTPException):
        engineering.begin(p.db, p.pid, p.ids["judge"], 2, p.spec)
    with pytest.raises(HTTPException):
        engineering.begin(p.db, p.pid, p.ids["lead"], 1, p.spec)
    proposal = prepare(p)
    assert begin(p)["stage"] == "BASELINE"
    p.do("PROPOSE", proposal)
    with pytest.raises(HTTPException):
        p.book("REVIEW_PLAN", "lead")
    with pytest.raises(HTTPException):
        view(p)
    assert not p.db.list("grants") and not p.db.list("tasks")


@pytest.mark.parametrize("invalid", ["missing_control", "worker_parent", "dependency", "receiver", "network"])
def test_rejects_uncontrolled_or_flat_handoff(pilot, invalid):
    p = pilot
    proposed = prepare(p)
    worker = proposed["plan"]["tasks"][1]
    if invalid == "missing_control":
        worker["charter"]["require"].pop()
    if invalid == "worker_parent":
        proposed["plan"]["nodes"][2]["parent"] = "root"
    if invalid == "dependency":
        worker["dependencies"] = []
    if invalid == "receiver":
        proposed["assignments"][worker["key"]]["receiver"] = p.ids["developer"]
    if invalid == "network":
        worker["charter"]["network"] = "host_policy"
    assert not p.finish(p.book("PROPOSE"), proposed)["accepted"]
    assert not p.db.list("tasks")


def test_missing_proofs_block_dispatch_but_allow_independent_review_and_return(pilot, monkeypatch):
    p = pilot
    decision = reviewed(p, False)
    shown = view(p)
    assert "native_files" in str(shown["blocked"])
    calls = []
    verified(monkeypatch, lambda *args: calls.append(True))
    with pytest.raises(HTTPException):
        approve(p, shown)
    with pytest.raises(HTTPException):
        delivery.approve(p.db, p.pid, decision)
    with pytest.raises(HTTPException):
        delivery.send_back(p.db, p.pid, decision, "no owner")
    assert calls == [] and not p.db.list("tasks")
    assert approve(p, shown, "return", "Scope changed")["stage"] == "PROPOSE"
    assert calls == [True] and not p.db.list("tasks")
    with pytest.raises(HTTPException):
        approve(p, shown)


def test_owner_scope_is_atomic_and_idempotent(pilot, monkeypatch):
    p = pilot
    decision = reviewed(p)
    shown = view(p)
    assert not shown["blocked"] and shown["decision"] == decision
    assert shown["instance"] == p.instance and shown["project_id"] == p.pid
    checks = []
    verified(monkeypatch, lambda *args: checks.append(True))
    result = approve(p, shown)
    assert result == approve(p, shown)
    assert checks == [True] and result["stage"] == "ACTIVE"
    state = p.db.get("planning_cases", p.pid)
    assert state["engineering"]["receipt"]["digest"] == shown["digest"]
    assert len(p.db.list("tasks", "project_id", p.pid)) == 2
    assert not p.db.list("host_work_orders") and not p.db.list("attempts")
    with pytest.raises(HTTPException):
        approve(p, dict(shown, digest="0" * 64))


@pytest.mark.parametrize("change", ["cancel", "revoke", "tamper", "expired", "proof", "instance", "crash"])
def test_changed_scope_or_failed_confirmation_cannot_leave_approval(pilot, monkeypatch, change):
    p = pilot
    reviewed(p)
    shown = view(p)

    def during_prompt(*args):
        if change == "cancel":
            raise HTTPException(403, "not verified")
        if change == "revoke":
            planning.close(p.db, p.pid, "stop", archive=False)
        if change == "proof":
            governance.withdraw(p.db, p.ids["worker"])
        if change == "instance":
            p.db.update("settings", "workbench-instance-v1", {"instance": "another"})
        if change in ("tamper", "expired"):
            state = deepcopy(p.db.get("planning_cases", p.pid))
            if change == "tamper":
                state["engineering"]["scope"] += " Publish."
            else:
                state["spec"]["expires_at"] = (now() - timedelta(seconds=1)).isoformat()
            p.db.put("planning_cases", state)
        if change == "crash":
            def crash(*args, **kwargs):
                raise RuntimeError("interrupted after task insert")
            monkeypatch.setattr(delivery, "bind", crash)

    verified(monkeypatch, during_prompt)
    with pytest.raises(RuntimeError if change == "crash" else HTTPException):
        approve(p, shown)
    state = p.db.get("planning_cases", p.pid)
    assert not state.get("approval") and not state["engineering"].get("receipt")
    assert not p.db.list("tasks") and not p.db.list("grants")

def test_scope_cannot_be_posted_with_browser_assertions_or_from_another_project(pilot, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from services.control_plane.local_workbench import install
    from services.control_plane.main import create_app
    p = pilot
    reviewed(p)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    install(app, dist, BUILD, p.instance)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    path = "/api/v1/workbench/projects/" + p.pid
    data = client.get(path).json()
    shown = data["approval"]
    assert not data["owner_available"] and shown["digest"] == view(p)["digest"]
    headers = {"Origin": "http://127.0.0.1:7100"}
    command = {"action": "approve", "digest": shown["digest"]}
    assert client.post(path + "/owner", json=command).status_code == 403
    assert client.post(path + "/owner", headers=headers, json={**command, "verified": True}).status_code == 422
    assert client.post(path + "/owner", headers=headers, json=command).status_code == 403
    other = engineering.register(p.db, key="other", goal="Other")["project_id"]
    assert client.post(path.replace(p.pid, other) + "/owner", headers=headers, json=command).status_code == 409
    assert not p.db.list("tasks")
    verified(monkeypatch, lambda *args: None)
    for _ in range(2):
        assert client.post(path + "/owner", headers=headers, json=command).json()["stage"] == "ACTIVE"
    active = client.get(path).json()
    assert active["receipt"]["digest"] == shown["digest"] and "approval" not in active


def test_verified_helper_must_be_the_pinned_binary_and_match_fresh_request(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from services.control_plane import windows_consent as consent
    binary = tmp_path / "helper.exe"
    binary.write_bytes(b"test only")
    expected = hashlib.sha256(binary.read_bytes()).hexdigest()
    monkeypatch.setattr(consent, "BINARY", binary)
    calls = []
    monkeypatch.setattr(consent.subprocess, "run", lambda *a, **kw:
                        calls.append(kw) or SimpleNamespace(returncode=0, stdout=b"verified:old"))
    with pytest.raises(HTTPException):
        consent.request("0" * 64, "Approve", "scope")
    assert not calls
    with pytest.raises(HTTPException):
        consent.request(expected, "Approve", "scope")
    with pytest.raises(HTTPException):
        consent.request(expected, "Approve", "scope")
    assert calls[0]["input"] != calls[1]["input"]
    binary.write_bytes(b"changed")
    with pytest.raises(HTTPException):
        consent.request(expected, "Approve", "scope")
    assert len(calls) == 2


@pytest.mark.parametrize("code, status, detail", [
    (4, 422, "核对窗口已关闭"),
    (5, 422, "未通过"),
    (6, 503, "验证程序"),
    (7, 422, "已取消"),
    (8, 503, "设备"),
    (0x80004002, 503, "0x80004002"),
    (0, 503, "回执"),
])
def test_windows_consent_failure_does_not_masquerade_as_a_role_denial(monkeypatch, code, status, detail):
    from types import SimpleNamespace
    from services.control_plane import windows_consent as consent
    monkeypatch.setattr(consent, "pinned", lambda _: True)
    calls = []

    def fail(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(returncode=code, stdout=b"do not display")

    monkeypatch.setattr(consent.subprocess, "run", fail)
    with pytest.raises(HTTPException) as failure:
        consent.request("pinned", "Connect", "check")
    assert len(calls) == 1
    assert failure.value.status_code == status and detail in failure.value.detail
    assert "do not display" not in failure.value.detail


def test_windows_consent_probe_requires_a_selected_route(monkeypatch):
    from types import SimpleNamespace
    from services.control_plane import windows_consent as consent
    monkeypatch.setattr(consent, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(consent, "pinned", lambda _: True)
    monkeypatch.setattr(consent, "windows_interactive_file_owner", lambda _: True)
    probe = SimpleNamespace(returncode=0, stdout=b"available")
    monkeypatch.setattr(consent.subprocess, "run", lambda *args, **kwargs: probe)
    assert not consent.available("test", "pinned")
    for route in (b"available:window", b"available:system"):
        probe.stdout = route
        assert consent.available("test", "pinned")
        with pytest.raises(HTTPException):
            consent.request("pinned", "Connect", "check")
    probe.returncode = 6
    assert not consent.available("test", "pinned")


def test_windows_consent_timeout_and_unavailable_adapter_fail_closed(monkeypatch):
    from services.control_plane import windows_consent as consent
    monkeypatch.setattr(consent, "pinned", lambda _: True)
    monkeypatch.setattr(consent, "windows_interactive_file_owner", lambda _: True)
    for error, status in [(consent.subprocess.TimeoutExpired("helper", 300), 408), (OSError("io"), 503)]:
        def fail(*args, **kwargs):
            raise error
        monkeypatch.setattr(consent.subprocess, "run", fail)
        assert not consent.available("test", "pinned")
        with pytest.raises(HTTPException) as failure:
            consent.request("pinned", "Connect", "check")
        assert failure.value.status_code == status


def test_interactive_recheck_keeps_device_error_before_prompt(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from services.control_plane import windows_consent as consent
    database = tmp_path / "owner.db"
    database.touch()
    monkeypatch.setattr(consent, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(consent, "pinned", lambda _: True)
    monkeypatch.setattr(consent, "windows_interactive_file_owner", lambda _: True)
    calls = []

    def check(args, **kwargs):
        calls.append(args[1:])
        if len(calls) == 1:
            return SimpleNamespace(returncode=0, stdout=b"available:system")
        if len(calls) == 2:
            return SimpleNamespace(returncode=1, stdout=b"")
        raise consent.subprocess.TimeoutExpired("helper", 10)

    monkeypatch.setattr(consent.subprocess, "run", check)
    assert consent.available(database, "pinned")
    for status in (503, 408):
        with pytest.raises(HTTPException) as failure:
            consent._confirm(database, "pinned", "Connect", "check")
        assert failure.value.status_code == status
    assert calls == [["--check"]] * 3


def test_exact_duplicate_concurrent_post_cannot_prompt_twice(pilot, monkeypatch):
    p = pilot
    reviewed(p)
    shown = view(p)
    calls = []

    def first(*args):
        calls.append(True)
        with pytest.raises(HTTPException, match="pending"):
            approve(p, shown)

    verified(monkeypatch, first)
    approve(p, shown)
    assert len(calls) == 1 and len(p.db.list("tasks")) == 2

def revision(p, event, before_review=None, **changes):
    from services.control_plane.planning import feedback
    state = p.db.get("planning_cases", p.pid)
    task = state["activation"]["tasks"][1]["task_id"]
    feedback.record(p.db, p.pid, dict(id=event, task_id=task, trigger="NEW_EVIDENCE", condition="UI clarification",
                    effect="Improve legibility", outcome="UNMEASURED", evidence=["brief"]))
    feedback.reopen(p.db, p.pid, event, [p.ids["worker"]])
    p.do("CHANGE_ADVICE", p.note(), "worker")
    update = {"description": "Clarify the local view", "receiver": p.ids["worker"], "tools": ["text", "files"],
              "retest": "check site", "handoff": "Use the project workspace", **changes}
    p.do("CHANGE_DRAFT", {"updates": {task: update}, "evidence": ["brief"], "reason": "Owner clarification"})
    work = p.book("REVIEW_CHANGE", "judge")
    if before_review:
        return before_review(task, work)
    result = p.finish(work, {"verdict": "ACCEPT", "proposal": work["context"]["proposal"],
                             "originals_verified": True, "boundary_verified": True,
                             "budget_verified": True, "evidence": ["brief"], "reason": "范围受限"})
    assert result["accepted"]
    return task, result["stage"]


def test_same_or_smaller_rights_no_prompt_expansion_only_after_delta(pilot, monkeypatch):
    from services.control_plane.planning import feedback
    p = pilot
    reviewed(p)
    calls = []
    verified(monkeypatch, lambda *args: calls.append(True))
    original = approve(p, view(p))
    tid, stage = revision(p, "wording")
    assert stage == "ACTIVE" and len(calls) == 1
    assert p.db.get("tasks", tid)["description"] == "Clarify the local view"
    assert revision(p, "narrow", write=["site/home"])[1] == "ACTIVE"
    assert revision(p, "wide", write=["site/home", "feedback"])[1] == "CHANGE_APPROVAL"
    shown = view(p)
    assert shown["delta"] == {tid: {"write": ["feedback"]}}
    with pytest.raises(HTTPException):
        feedback.reapprove(p.db, p.pid, shown["decision"])
    assert p.db.get("tasks", tid)["charter_spec"]["write"] == ["site/home"]
    assert len(calls) == 1
    new = approve(p, shown)
    assert new == approve(p, shown)
    assert new["digest"] != original["digest"] and len(calls) == 2
    assert p.db.get("tasks", tid)["charter_spec"]["write"] == ["site/home", "feedback"]
    assert len(p.db.list("tasks")) == 2
    state = p.db.get("planning_cases", p.pid)
    delivery.verify_binding(p.db, state, p.db.get("tasks", tid))
    assert state["engineering"]["receipt"] == original

def test_native_consent_uses_configured_store_path_untouched(pilot, monkeypatch, tmp_path):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from services.control_plane import windows_consent as consent
    from services.control_plane.local_workbench import install
    from services.control_plane.main import create_app
    from services.control_plane.store import Store
    p = pilot
    reviewed(p)
    db = Store()
    assert isinstance(db.path, str)
    expected = Path(db.path).resolve()
    shown = view(p)
    seen = []

    def check(path, pin, *, interactive=False):
        assert path.resolve() == expected
        assert isinstance(interactive, bool)
        return pin == "c" * 64

    def reject(pin, title, detail):
        assert shown["digest"] in detail and p.pid in title
        seen.append(title)
        raise HTTPException(403, "canceled by test")

    monkeypatch.setattr(consent, "available", check)
    monkeypatch.setattr(consent, "request", reject)
    dist = tmp_path / "web"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    install(app, dist, BUILD, p.instance, "c" * 64)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    for operation, reason in [("approve", ""), ("return", "More detail")]:
        result = client.post("/api/v1/workbench/projects/" + p.pid + "/owner",
                             headers={"Origin": "http://127.0.0.1:7100"},
                             json={"action": operation, "digest": shown["digest"], "reason": reason})
        assert result.status_code == 403 and result.json()["detail"] == "canceled by test"
    assert len(seen) == 2 and not p.db.list("tasks")

def test_change_withdrawal_after_reservation_settles_once_without_edit(pilot, monkeypatch):
    p = pilot
    reviewed(p)
    verified(monkeypatch, lambda *args: None)
    approve(p, view(p))

    def withdraw(task, work):
        before = p.db.get("tasks", task)
        budget = p.db.get("planning_cases", p.pid)["budget"]
        governance.withdraw(p.db, p.ids["worker"])
        answer = {"verdict": "ACCEPT", "proposal": work["context"]["proposal"],
                  "originals_verified": True, "boundary_verified": True,
                  "budget_verified": True, "evidence": ["brief"], "reason": "Reviewed wording"}
        receipt = p.finish(work, answer)
        assert receipt == p.finish(work, answer)
        state = p.db.get("planning_cases", p.pid)
        assert not receipt["accepted"] and state["pending"] is None
        assert state["budget"]["tokens"] == budget["tokens"] + 10
        assert state["budget"]["reserved"] == 0
        assert p.db.get("tasks", task) == before
        assert state["stage"] == "REVIEW_CHANGE" and task in state["holds"]

    revision(p, "withdrawn", before_review=withdraw)

@pytest.mark.parametrize("running", [None, "b" * 40])
def test_new_or_unbound_runtime_cannot_reuse_approval(pilot, monkeypatch, running):
    from services.control_plane import local_workbench
    p = pilot
    reviewed(p)
    verified(monkeypatch, lambda *args: None)
    approve(p, view(p))
    state = p.db.get("planning_cases", p.pid)
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", running)
    for task in state["activation"]["tasks"]:
        with pytest.raises(HTTPException, match="release"):
            delivery.verify_binding(p.db, state, task)
