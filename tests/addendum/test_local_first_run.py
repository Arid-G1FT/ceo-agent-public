"""A fresh instance is not a migration, grant, receipt, or substitute for an executor."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
import os
import sqlite3

import pytest

from scripts.local_first_run import first_instance
from services.control_plane.store import Store


@pytest.fixture(name="tmp_path")
def first_run_workspace(tmp_path_factory):
    """Only these tests need a real instance directory outside the release checkout."""
    checkout = Path(__file__).resolve().parents[2]
    base = tmp_path_factory.getbasetemp().resolve()
    if base.is_relative_to(checkout):
        # The PR gate keeps TEMP/TMP/TMPDIR inside the checkout to retain evidence.
        # GitHub's RUNNER_TEMP (or the local checkout's parent) is independent of those.
        base = Path(os.environ.get("RUNNER_TEMP") or checkout.parent).resolve(strict=True)
    if not base.is_dir() or base.is_relative_to(checkout):
        pytest.fail("set RUNNER_TEMP to a writable directory outside the checkout")
    with TemporaryDirectory(prefix="ceo-first-run-test-", dir=base) as folder:
        yield Path(folder)


def test_release_checkout_and_descendants_remain_invalid(monkeypatch):
    import scripts.local_first_run as mod
    checkout = Path(__file__).resolve().parents[2]
    def staging_is_not_allowed(**_):
        pytest.fail("checkout validation must precede creation of any files")
    monkeypatch.setattr(mod, "TemporaryDirectory", staging_is_not_allowed)
    for directory in (checkout, checkout / "scripts" / "forbidden-instance"):
        with pytest.raises(ValueError, match="outside the release checkout"):
            first_instance(directory, "Keep release source and live data separate")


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
        raise OSError("simulated unavailable atomic rename")
    monkeypatch.setattr(mod, "_publish_directory", fail)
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


def _names_link_target(raw_text, expected):
    # Windows readlink returns the substitute name, which can include the
    # extended-length prefix. Compare the whole local path without following it.
    if isinstance(expected, PureWindowsPath):
        return PureWindowsPath(raw_text) in (expected, PureWindowsPath("//?/" + expected.as_posix()))
    return raw_text == os.fspath(expected)


def test_windows_readlink_spellings_preserve_full_path():
    target = PureWindowsPath("D:/a/_temp/test/other")
    assert _names_link_target("D:/a/_temp/test/other", target)
    assert _names_link_target("//?/D:/a/_temp/test/other", target)
    assert not _names_link_target("//?/D:/a/_temp/different/other", target)


@pytest.mark.parametrize("occupant", ["empty_dir", "file", "marker", "sqlite_journal", "symlink", "dangling"])
def test_a_creator_at_the_final_rename_wins_and_is_not_modified(tmp_path, monkeypatch, occupant):
    import scripts.local_first_run as mod
    publish = mod._publish_directory
    target = tmp_path / "new"
    other = tmp_path / "other"
    link_before = None

    def publish_after_competing_creator(candidate, destination):
        nonlocal link_before
        assert destination == target and not target.exists()
        assert [p.name for p in candidate.iterdir()] == ["kernel.sqlite3"]
        if occupant in ("empty_dir", "marker", "sqlite_journal"):
            target.mkdir()
            if occupant != "empty_dir":
                name = "note.txt" if occupant == "marker" else "kernel.sqlite3-journal"
                (target / name).write_bytes(b"keep")
        elif occupant == "file":
            target.write_bytes(b"keep")
        else:
            if occupant == "symlink":
                other.mkdir()
            try:
                target.symlink_to(other, target_is_directory=True)
            except OSError:
                pytest.skip("this Windows account cannot create test symlinks")
            link_before = os.readlink(target), target.lstat()
            assert _names_link_target(link_before[0], other)
        publish(candidate, destination)  # real no-replace primitive; not a stub

    monkeypatch.setattr(mod, "_publish_directory", publish_after_competing_creator)
    with pytest.raises(FileExistsError):
        first_instance(target, "Keep a destination occupied by another initializer")
    if occupant in ("symlink", "dangling"):
        raw_text, identity = link_before
        assert target.is_symlink() and os.readlink(target) == raw_text
        assert os.path.samestat(identity, target.lstat())
        if occupant == "dangling":
            assert not other.exists()
        else:
            assert other.is_dir() and not any(other.iterdir())
    elif occupant == "file":
        assert target.read_bytes() == b"keep"
    elif occupant == "empty_dir":
        assert target.is_dir() and not any(target.iterdir())
    else:
        marker, = target.iterdir()
        assert marker.name == ("note.txt" if occupant == "marker" else "kernel.sqlite3-journal")
        assert marker.read_bytes() == b"keep"
    assert not list(tmp_path.glob(".ceo-initialize-*"))


def test_filesystem_without_exclusive_rename_refuses_without_fallback(tmp_path, monkeypatch):
    import ctypes
    import errno
    import scripts.local_first_run as mod
    if mod.os.name == "nt":
        def unavailable(*_):
            raise OSError(errno.ENOTSUP, "no exclusive rename")
        monkeypatch.setattr(mod.os, "rename", unavailable)
    elif mod.sys.platform.startswith("linux"):
        monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: object())  # libc without renameat2
    with pytest.raises(OSError) as denied:
        first_instance(tmp_path / "new", "Do not degrade to a replacing rename")
    assert denied.value.errno == errno.ENOTSUP
    assert not list(tmp_path.iterdir())
