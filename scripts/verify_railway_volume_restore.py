"""Run the C03 export and isolated restore in the target's private Railway Console."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import pwd
import sqlite3
import sys
import tempfile


def project_state(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT id, data FROM projects ORDER BY id").fetchall()
    return len(rows), hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def check():
    deployment = "00000000-0000-4000-8000-000000000011"
    assert os.environ["RAILWAY_DEPLOYMENT_ID"] == deployment
    assert os.environ["RAILWAY_SERVICE_ID"] == "00000000-0000-4000-8000-000000000013"
    assert os.environ["RAILWAY_ENVIRONMENT_ID"] == "00000000-0000-4000-8000-000000000003"
    assert os.getuid() == 0 and Path("/data").is_mount()
    assert os.environ["RAILWAY_VOLUME_MOUNT_PATH"] == "/data"
    live = Path("/data/kernel")
    account = pwd.getpwnam("nobody")
    assert live.resolve(strict=True) == live and live.stat().st_uid == account.pw_uid
    os.umask(0o077)
    scratch = Path(tempfile.mkdtemp(prefix="cloud01-c03-", dir="/data"))
    os.chown(scratch, account.pw_uid, account.pw_gid)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.environ.clear()
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_MAX_REQUESTS="0", CEO_AGENT_MAX_TOKENS="0")
    sys.path.insert(0, "/app")
    from services.control_plane.store import Store
    from services.control_plane.system_ops import create_backup, restore_drill
    for mode, root in (("current", live), ("synthetic", scratch)):
        dbfile = root / "kernel.sqlite3"
        backups = root / "backups"
        os.environ.update(CEO_AGENT_DB=str(dbfile), CEO_AGENT_BACKUPS=str(backups),
                          CEO_AGENT_ARTIFACTS=str(root / "artifacts"),
                          CEO_AGENT_LEDGER=str(root / "real-usage-ledger.json"))
        if mode == "current":
            assert dbfile.resolve(strict=True) == dbfile
        else:
            Store().insert("projects", {"project_id": "c03-synthetic", "title": "C03 restore drill"})
        before = project_state(dbfile)
        backup = create_backup()
        assert Path(backup["storage_path"]).resolve(strict=True).parent == backups
        if mode == "synthetic":
            disposable = root / "disposable.sqlite3"
            assert not disposable.exists()
            with closing(sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(disposable)) as dst:
                    src.backup(dst)
            assert disposable.resolve(strict=True).parent == scratch and project_state(disposable) == before
            disposable.unlink()
            assert not disposable.exists()
        result = restore_drill(backup["backup_id"])
        restored = Path(result["database_path"]).resolve(strict=True)
        assert restored.is_relative_to(backups / "restore-drills") and restored != dbfile
        assert result["status"] == "PASSED" and not result["execution_enabled"]
        assert result["reference_integrity_verified"] and result["hash_verified"]
        assert project_state(restored) == before
        Store(path=restored)
        Store(path=restored)
        assert project_state(restored) == project_state(dbfile) == before
        print("C03", mode, "id", backup["backup_id"], flush=True)
        print("C03", mode, "zip", backup["sha256"], flush=True)
        print("C03", mode, "projects", before[0], before[1], flush=True)
        print("C03", mode, "restore", result["status"], result["rto_seconds_observed"], result["budget_restore"], flush=True)
    print("C03", "CHECKEND", flush=True)


if __name__ == "__main__":
    check()
