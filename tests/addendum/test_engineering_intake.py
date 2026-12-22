"""No execution, authority or fake completions at registration and adoption."""
from datetime import timedelta

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import Goal, Project, now
from services.control_plane.host_common import emit, fingerprint
from services.control_plane.planning import authorize
from services.control_plane.store import Store


def registered(tmp_path, lab):
    from services.control_plane.planning.engineering import adopt
    source = Store(tmp_path / "source.db")
    people = {}
    for role in ("root", "manager", "worker", "reviewer"):
        cap = lab.cap(role)
        source.insert("host_capabilities", cap)
        people[cap["capability_id"]] = cap["declaration"]
    ids = list(people)
    spec = {"mode": "OFFLINE", "lead": ids[0], "reviewer": ids[-1], "executors": ids[1:3],
            "experts": [], "materials": [{"id": "brief", "version": "1", "summary": "Scope", "kind": "FACT"}],
            "quality": "Tests", "execution_tools": ["text", "files"],
            "execution_budget": {"requests": 10, "tokens": 8000},
            "budget": {"requests": 20, "tokens": 20000, "cash_micros": 0, "max_call_tokens": 500},
            "expires_at": (now() + timedelta(days=1)).isoformat(),
            "search_until": (now() + timedelta(hours=2)).isoformat(),
            "target": 1, "max_paths": 1, "duplicate_limit": 1, "roundtable": False}
    fields = dict(title="Existing project", goal="Local build", constraints=["offline"], expected_deliverables=["site"])
    entry = {"request": dict(fields, key="stable", spec=spec, dot="root"), "actors": fingerprint(people)}
    project = source.insert("projects", Project(**fields, created_by=ids[0],
                            metadata={"execution_mode": "host", "engineering": entry}))
    pid = project["project_id"]
    source.insert("goals", Goal(project_id=pid, description=project["goal"]))
    emit(source, pid, "ENGINEERING_REGISTERED", {"root": ids[0], "request": fingerprint(entry)})
    return source, pid, spec, adopt


def test_adopt_same_id_without_authority_and_replay(tmp_path, lab, monkeypatch):
    source, pid, spec, adopt = registered(tmp_path, lab)
    before = source.path.read_bytes()
    target = Store(tmp_path / "official.db")
    first = adopt(target, source.path, pid)
    assert first == adopt(target, source.path, pid)
    assert first["project_id"] == pid and first["stage"] == "SCOPING"
    assert target.get("projects", pid) == source.get("projects", pid)
    assert target.get("planning_cases", pid)["authorization"] is None
    assert target.events(pid)["items"][0]["event_id"] == source.events(pid)["items"][0]["event_id"]
    assert len(target.list("host_capabilities")) == 4
    assert source.path.read_bytes() == before
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    with pytest.raises(HTTPException):
        authorize(target, pid, spec)
    for table in ("grants", "tasks", "attempts", "host_work_orders", "responsibility_nodes"):
        assert target.list(table) == []


def test_adoption_refuses_source_with_authority_or_changed_event(tmp_path, lab):
    source, pid, _, adopt = registered(tmp_path, lab)
    target = Store(tmp_path / "live.db")
    source.insert("settings", {"setting_id": "verified-host:forged", "enabled": True})
    with pytest.raises(HTTPException):
        adopt(target, source.path, pid)
    assert not target.list("projects")


def test_registration_does_not_require_actors_or_allow_legacy_execution(lab):
    from services.control_plane.planning.engineering import register, revise
    data = {"key": "first", "goal": "先规划本地开发，暂不改代码"}
    first = register(lab.db, **data)
    pid = first["project_id"]
    assert first == register(lab.db, **data)
    assert first["stage"] == "SCOPING"
    with pytest.raises(HTTPException):
        register(lab.db, key="first", goal="different")
    scope = revise(lab.db, pid, first["version"], "封面、首页、详情")
    assert scope["version"] == first["version"] + 1
    with pytest.raises(HTTPException):
        revise(lab.db, pid, first["version"], "stale edits")
    lab.post(f"/api/v1/projects/{pid}/plan", {}, 409)
    assert not lab.db.list("tasks") and not lab.db.list("host_capabilities")


def test_stage_only_touches_fresh_output(tmp_path, lab):
    from scripts.local_kernel import stage
    source, pid, _, _ = registered(tmp_path, lab)
    base = Store(tmp_path / "previous.db")
    old = base.insert("projects", Project(title="Earlier", goal="Keep this"))
    before = base.path.read_bytes()
    output = tmp_path / "new.db"
    report = stage(base.path, source.path, output, pid)
    assert report["instance"] and report["project"] == pid
    assert base.path.read_bytes() == before
    assert Store(output).get("projects", old["project_id"]) == old
    with pytest.raises(FileExistsError):
        stage(base.path, source.path, output, pid)
    base.insert("attempts", {"status": "RUNNING"})
    with pytest.raises(RuntimeError, match="in flight"):
        stage(base.path, source.path, tmp_path / "blocked.db", pid)

@pytest.mark.parametrize("change", [
    {"project_id": "different"}, {"description": "other"}, {"status": "ACHIEVED"},
])
def test_adoption_checks_the_only_goal(tmp_path, lab, change):
    source, pid, _, adopt = registered(tmp_path, lab)
    target = Store(tmp_path / "live.db")
    source.update("goals", source.list("goals")[0]["goal_id"], change)
    with pytest.raises(HTTPException, match="goal"):
        adopt(target, source.path, pid)
    assert not target.list("goals") and not target.list("projects")


def test_generic_decisions_cannot_authorize_drafts(lab):
    from packages.contracts.schemas import Decision
    from services.control_plane.coordinator_gateway import KernelGateway
    from services.control_plane.planning.engineering import register
    pid = register(lab.db, key="project", goal="Plan")["project_id"]
    body = dict(project_id=pid, reason="Permission", requested_action={"capability": "files"})
    lab.post("/api/v1/decisions", body, 409)
    with pytest.raises(HTTPException, match="engineering"):
        KernelGateway(lab.db).call("decision", body, "test")
    assert not lab.db.list("decisions")
    decision = lab.db.insert("decisions", Decision(**body, decision_type="APPROVAL"))
    lab.post("/api/v1/decisions/" + decision["decision_id"] + "/approve", {}, 409)
    assert not lab.db.list("grants")
    assert lab.db.get("decisions", decision["decision_id"])["status"] == "PENDING"
    body["project_id"] = lab.post("/api/v1/projects", {"title": "Old", "goal": "Legacy"})["project_id"]
    granted = lab.post("/api/v1/decisions", body, 201)
    lab.post("/api/v1/decisions/" + granted["decision_id"] + "/approve", {}, 200)
    assert len(lab.db.list("grants")) == 1
