"""Local C03 rehearsal. Every path is an isolated pytest fixture."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from services.control_plane.store import Store
from services.control_plane.system_ops import create_backup, restore_drill


def project_state(database):
    with closing(sqlite3.connect(database)) as db:
        rows = db.execute("SELECT id, data FROM projects ORDER BY id").fetchall()
    return {"count": len(rows), "sha256": hashlib.sha256(json.dumps(rows).encode()).hexdigest()}


def test_backup_delete_disposable_copy_restore_and_verify(tmp_path, monkeypatch):
    source = tmp_path / "source.sqlite3"
    monkeypatch.setenv("CEO_AGENT_DB", str(source))
    monkeypatch.setenv("CEO_AGENT_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "synthetic-ledger.json"))
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    key = str(uuid.uuid4())
    Store().insert("projects", {"project_id": key, "title": "C03 synthetic local drill"})
    before = project_state(source)
    backup = create_backup()

    # Exercise loss on a disposable database, keeping the source and backup available.
    disposable = tmp_path / "disposable.sqlite3"
    with closing(sqlite3.connect(source)) as original, closing(sqlite3.connect(disposable)) as copy:
        original.backup(copy)
    assert project_state(disposable) == before
    disposable.unlink()
    assert not disposable.exists()

    result = restore_drill(backup["backup_id"])
    recovered = Path(result["database_path"])
    assert recovered.is_relative_to(tmp_path)
    assert result["reference_integrity_verified"] and result["hash_verified"]
    assert result["execution_enabled"] is False
    assert result["budget_restore"] == "BLOCKED_MISSING_LEDGER"
    assert project_state(recovered) == before
    Store(path=recovered)
    Store(path=recovered)
    assert project_state(recovered) == before == project_state(source)
    print(json.dumps({"scope": "local synthetic SQLite only", "backup_sha256": backup["sha256"],
                      "before": before, "restored": project_state(recovered), "repeat_migration": "same",
                      "original_available_for_rollback": source.exists(), "disposable_removed": True,
                      "observed_restore_seconds": result["rto_seconds_observed"]}, ensure_ascii=False))
