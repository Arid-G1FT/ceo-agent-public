"""No execution, authority or fake completions at registration and adoption."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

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


def test_stage_cli_can_retry_same_output_after_validation_failure(tmp_path, lab):
    from services.control_plane.planning.engineering import register
    source, pid, _, _ = registered(tmp_path, lab)
    web = Store(tmp_path / "web.db")
    web_pid = register(web, key="current", goal="Local work")["project_id"]
    base = Store(tmp_path / "base.db")
    old = base.insert("projects", Project(title="Existing", goal="Keep"))
    paths = [base.path, source.path, web.path]
    inputs = [p.read_bytes() for p in paths]
    folder = tmp_path / "release"
    folder.mkdir()
    output = folder / "next.db"

    def run(registration, project):
        return subprocess.run(
            [sys.executable, "-m", "scripts.local_kernel", "stage", "--base", str(base.path),
             "--registration", str(registration), "--output", str(output), "--project", project],
            cwd=Path(__file__).resolve().parents[2], text=True, capture_output=True, timeout=30)

    rejected = run(web.path, web_pid)
    assert rejected.returncode != 0 and "single registration" in rejected.stderr
    assert list(folder.iterdir()) == []
    staged = run(source.path, pid)
    assert staged.returncode == 0, staged.stderr
    assert json.loads(staged.stdout)["project"] == pid
    assert list(folder.iterdir()) == [output]
    db = Store(output)
    assert db.get("projects", old["project_id"]) == old
    assert db.get("planning_cases", pid)["authorization"] is None
    assert not db.list("tasks") and not db.list("grants")
    committed = output.read_bytes()
    duplicate = run(source.path, pid)
    assert duplicate.returncode != 0 and "FileExistsError" in duplicate.stderr
    assert output.read_bytes() == committed
    assert [p.read_bytes() for p in paths] == inputs


def test_stage_competing_publishers_leave_only_the_winner(tmp_path, lab, monkeypatch):
    from scripts import local_kernel
    source, pid, _, _ = registered(tmp_path, lab)
    base = Store(tmp_path / "base.db")
    folder = tmp_path / "release"
    folder.mkdir()
    output = folder / "next.db"
    ready = Barrier(2)
    prepare = local_kernel._prepare_store

    def prepared(*args):
        result = prepare(*args)
        # A complete candidate exists, but neither caller has published it yet.
        ready.wait(timeout=10)
        return result

    def run():
        try:
            return local_kernel.stage(base.path, source.path, output, pid)
        except FileExistsError:
            return None

    monkeypatch.setattr(local_kernel, "_prepare_store", prepared)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run) for _ in range(2)]
        winners = [result for f in futures if (result := f.result()) is not None]
    assert len(winners) == 1
    assert local_kernel.identify(Store(output)) == winners[0]["instance"]
    assert list(folder.iterdir()) == [output]


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_stage_never_overwrites_existing_release_files(tmp_path, lab, suffix):
    from scripts.local_kernel import stage
    source, pid, _, _ = registered(tmp_path, lab)
    base = Store(tmp_path / "base.db")
    folder = tmp_path / "release"
    folder.mkdir()
    existing = folder / ("next.db" + suffix)
    existing.write_bytes(b"preserve this file")
    with pytest.raises(FileExistsError):
        stage(base.path, source.path, folder / "next.db", pid)
    assert existing.read_bytes() == b"preserve this file"
    assert list(folder.iterdir()) == [existing]


def test_stage_snapshots_committed_wal_without_changing_journal_mode(tmp_path, lab):
    from scripts.local_kernel import stage
    source, pid, _, _ = registered(tmp_path, lab)
    base = Store(tmp_path / "base.db")
    output = tmp_path / "next.db"
    with closing(sqlite3.connect(base.path)) as live:
        assert live.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        live.execute("BEGIN")
        live.execute("SELECT COUNT(*) FROM projects").fetchone()  # hold an earlier WAL snapshot
        old = base.insert("projects", Project(title="Existing", goal="Keep WAL data"))
        assert (tmp_path / "base.db-wal").stat().st_size > 0
        stage(base.path, source.path, output, pid)
        with closing(sqlite3.connect(output)) as staged:
            assert staged.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert staged.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert Store(output).get("projects", old["project_id"]) == old


def test_stage_last_step_failure_cleans_private_candidate(tmp_path, lab, monkeypatch):
    from scripts import local_kernel
    source, pid, _, _ = registered(tmp_path, lab)
    base = Store(tmp_path / "base.db")
    folder = tmp_path / "release"
    folder.mkdir()

    def failed_identity(db):
        assert db.get("planning_cases", pid)["stage"] == "SCOPING"
        raise RuntimeError("could not persist instance")

    monkeypatch.setattr(local_kernel, "identify", failed_identity)
    with pytest.raises(RuntimeError, match="persist instance"):
        local_kernel.stage(base.path, source.path, folder / "next.db", pid)
    assert list(folder.iterdir()) == []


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
