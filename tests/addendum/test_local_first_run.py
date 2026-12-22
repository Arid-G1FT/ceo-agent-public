"""A fresh instance is not a migration, grant, receipt, or substitute for an executor."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3

import pytest

from scripts.local_first_run import first_instance
from services.control_plane.store import Store


def test_new_project_is_unprivileged_and_isolated(tmp_path, monkeypatch):
    unrelated = tmp_path / "other.db"
    unrelated.write_bytes(b"must never be opened")
    monkeypatch.setenv("CEO_AGENT_DB", str(unrelated))
    result = first_instance(tmp_path / "first", "Make a reading list")
    target = Path(result["database"])
    assert target.parent == tmp_path / "first" and unrelated.read_bytes() == b"must never be opened"
    assert result["stage"] == "SCOPING" and result["authority"] == "NONE"
    db = Store(target)
    case = db.get("planning_cases", result["project"])
    assert case["authorization"] is None and not case["bindings"] and not case["engineering"]["source"]
    assert db.get("projects", result["project"])["status"] == "DRAFT"
    assert db.get("projects", result["project"])["goal"] == "Make a reading list"
    assert db.get("settings", "workbench-instance-v1")["instance"] == result["instance"]
    assert {r["event_type"] for r in db.events(result["project"])["items"]} == {"ENGINEERING_REGISTERED", "WORKBENCH_UPDATED"}
    for table in ("tasks", "grants", "policy_grants", "attempts", "devices", "host_work_orders",
                  "host_capabilities", "coordinator_sessions", "routines", "schedules", "provider_events"):
        assert not db.list(table)
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    original = sha256(target.read_bytes()).digest()
    with pytest.raises(FileExistsError):
        first_instance(target.parent, "Retry is not a new project")
    assert sha256(target.read_bytes()).digest() == original


def test_refuse_existing_or_invalid_destination_and_invalid_goal(tmp_path):
    other = tmp_path / "saved"
    other.mkdir()
    marker = other / "retained"
    marker.write_bytes(b"safe")
    for collision in (other, marker):
        with pytest.raises(FileExistsError):
            first_instance(collision, "No change")
    with pytest.raises(ValueError):
        first_instance(Path("relative"), "No change")
    with pytest.raises(ValueError):
        first_instance(tmp_path / "x" / ".." / "new", "No change")
    with pytest.raises(ValueError):
        first_instance(tmp_path / "invalid-goal", "   ")
    assert marker.read_bytes() == b"safe"
    assert {p.name for p in tmp_path.iterdir()} == {"saved"}


def test_publication_failure_leaves_no_partial_instance(tmp_path, monkeypatch):
    import scripts.local_first_run as mod
    def fail(*_):
        raise OSError("simulated unsupported local link")
    monkeypatch.setattr(mod.os, "link", fail)
    with pytest.raises(OSError, match="simulated"):
        first_instance(tmp_path / "fresh", "No half database")
    assert list(tmp_path.iterdir()) == []


def test_racing_initializers_do_not_overwrite_winner(tmp_path):
    def try_start(goal):
        try:
            return first_instance(tmp_path / "shared", goal)
        except FileExistsError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(try_start, ["One task", "Different task"]))
    winners = [r for r in results if r]
    assert len(winners) == 1
    db = Store(Path(winners[0]["database"]))
    assert len(db.list("projects")) == 1 and not db.list("tasks") and not db.list("grants")


def test_refuse_linked_parent(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    link = tmp_path / "redirect"
    try:
        link.symlink_to(parent, target_is_directory=True)
    except OSError:
        pytest.skip("this Windows account cannot create test symlinks")
    with pytest.raises(ValueError):
        first_instance(link / "new", "Do not redirect")
    assert not list(parent.iterdir())


def test_unsettled_private_database_is_not_published(tmp_path, monkeypatch):
    import scripts.local_first_run as mod
    real_identify = mod.identify

    def identify_with_companion(store):
        result = real_identify(store)
        Path(str(store.path) + "-wal").touch()
        return result

    monkeypatch.setattr(mod, "identify", identify_with_companion)
    with pytest.raises(RuntimeError, match="sidecar"):
        first_instance(tmp_path / "new", "No partial database")
    assert list(tmp_path.iterdir()) == []


def test_new_foreign_file_during_publication_is_preserved(tmp_path, monkeypatch):
    target = tmp_path / "new"
    real_mkdir = Path.mkdir

    def populated_mkdir(directory, *args, **kwargs):
        real_mkdir(directory, *args, **kwargs)
        if directory == target:
            (directory / "kernel.sqlite3-journal").write_bytes(b"another process")

    monkeypatch.setattr(Path, "mkdir", populated_mkdir)
    with pytest.raises(FileExistsError, match="no longer empty"):
        first_instance(target, "Never attach another database's journal")
    assert [p.name for p in target.iterdir()] == ["kernel.sqlite3-journal"]
    assert (target / "kernel.sqlite3-journal").read_bytes() == b"another process"
