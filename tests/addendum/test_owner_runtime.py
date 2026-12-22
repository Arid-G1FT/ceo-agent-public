"""Local runtime receipt tests; no actual configured service or database."""
from dataclasses import replace
import os

import pytest


from services.control_plane import owner_return, owner_runtime


@pytest.fixture
def enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = tmp_path / "fixture.db"
    path.touch()
    monkeypatch.setenv("CEO_AGENT_DB", str(path))
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    monkeypatch.setenv("CEO_AGENT_LOCAL_DRAFTS", "1")
    monkeypatch.setenv(owner_runtime.OPT_IN, "1")
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "fixture-dot")
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    monkeypatch.delenv("CEO_AGENT_DB_EXISTING_ONLY", raising=False)
    monkeypatch.setattr(owner_runtime, "_windows", lambda: True)
    monkeypatch.setattr(owner_runtime, "_private_dir", lambda path: path.mkdir(parents=True))
    monkeypatch.setattr(owner_runtime, "_crypt", lambda data, **kw: data)
    monkeypatch.setattr(owner_runtime, "_process_started", lambda pid: 88 if pid == os.getpid() else None)
    monkeypatch.setattr(owner_return, "windows_interactive_file_owner", lambda path, **kw: True)
    return path.resolve()


def test_opt_in_binds_exact_process_path_and_flags_without_credentials(enabled, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_ADMIN_KEY_SHA256", "no-secret-must-be-copied")
    path, receipt = owner_runtime._begin(local=True)
    assert receipt.database == str(enabled)
    assert receipt.pid == os.getpid() and receipt.started == 88
    assert receipt.dot_root == "fixture-dot" and receipt.planning == receipt.local_drafts == "1"
    assert "no-secret-must-be-copied" not in path.read_text(encoding="utf8")
    assert owner_runtime.load(receipt.instance) == receipt
    assert owner_runtime.active() == [receipt]


@pytest.mark.parametrize("case", ["not_local", "disabled", "not_drafts", "railway", "wrong_owner", "postgres"])
def test_owner_receipt_is_not_created_without_local_opt_in_and_owner(enabled, monkeypatch, case):
    local = case != "not_local"
    if case == "disabled":
        monkeypatch.delenv(owner_runtime.OPT_IN)
    elif case == "not_drafts":
        monkeypatch.setenv("CEO_AGENT_LOCAL_DRAFTS", "0")
    elif case == "railway":
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "cloud-fixture")
    elif case == "wrong_owner":
        monkeypatch.setattr(owner_return, "windows_interactive_file_owner", lambda path, **kw: False)
    elif case == "postgres":
        monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "postgres")
    if case in {"postgres", "wrong_owner"}:
        with pytest.raises(ValueError):
            owner_runtime._begin(local=local)
    else:
        assert owner_runtime._begin(local=local) is None
    assert not owner_runtime._root().exists()


@pytest.mark.parametrize("case", ["dead_pid", "pid_reused", "aged", "wrong_owner", "db_replaced", "tampered"])
def test_stale_or_unverified_receipt_is_rejected(enabled, monkeypatch, case):
    path, receipt = owner_runtime._begin(local=True)
    if case == "dead_pid":
        monkeypatch.setattr(owner_runtime, "_process_started", lambda pid: None)
    elif case == "pid_reused":
        monkeypatch.setattr(owner_runtime, "_process_started", lambda pid: 89)
    elif case == "aged":
        clock = owner_runtime.time.time()
        monkeypatch.setattr(owner_runtime.time, "time", lambda: clock + owner_runtime.TTL + 1)
    elif case == "wrong_owner":
        monkeypatch.setattr(owner_return, "windows_interactive_file_owner", lambda path, **kw: False)
    elif case == "db_replaced":
        other = enabled.with_name("other.db")
        other.touch()
        owner_runtime._publish(path, replace(receipt, database=str(other.resolve())))
    else:
        path.write_bytes(b"[]")
    with pytest.raises(ValueError):
        owner_runtime.load(receipt.instance)
    assert owner_runtime.active() == []


def test_local_app_startup_publishes_for_lifespan_and_shutdown_removes(enabled):
    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        items = owner_runtime.active()
        assert len(items) == 1 and items[0].database == str(enabled)
    assert owner_runtime.active() == []
