import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen
from uuid import uuid4
from zipfile import ZipFile

import psycopg
import pytest
from fastapi.testclient import TestClient

from scripts.offsite_recovery_key import ARCHIVE, DIGEST, URL, public_recipient
from services.control_plane.main import create_app
from services.control_plane.routines import execute_schedule
from services.control_plane.store import Store
from test_cloud_business_store import database_cluster


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pg_recovery", ROOT / "deploy/cloud-business/pg_recovery.py")
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def bind(monkeypatch, env):
    for key in list(os.environ):
        if key.startswith("PG"):
            monkeypatch.delenv(key)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "postgres")


@pytest.fixture(scope="module")
def independent_target(tmp_path_factory):
    return database_cluster.__wrapped__(tmp_path_factory)


def windows_age_tools(tmp_path, cache, digest, download):
    with (cache.open("rb") if cache.is_file() else download(URL, timeout=45)) as response:
        data = response.read(24 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("pinned age release digest mismatch")
    with ZipFile(io.BytesIO(data)) as z:
        for name in ("age.exe", "age-keygen.exe"):
            (tmp_path / name).write_bytes(z.read("age/" + name))
    return tmp_path / "age.exe", tmp_path / "age-keygen.exe"


def test_clean_checkout_verifies_the_downloaded_windows_age_bundle(tmp_path):
    with io.BytesIO() as buffer:
        with ZipFile(buffer, "w") as z:
            z.writestr("age/age.exe", b"fixture-encryptor")
            z.writestr("age/age-keygen.exe", b"fixture-keygen")
        data = buffer.getvalue()
    cache = tmp_path / "missing-cache.zip"
    def download(url, timeout):
        assert url == URL and timeout > 0
        return io.BytesIO(data)
    with pytest.raises(ValueError, match="digest mismatch"):
        windows_age_tools(tmp_path, cache, "0" * 64, download)
    assert not (tmp_path / "age.exe").exists()
    enc, gen = windows_age_tools(tmp_path, cache, hashlib.sha256(data).hexdigest(), download)
    assert enc.read_bytes() == b"fixture-encryptor" and gen.read_bytes() == b"fixture-keygen"
    assert not cache.exists()


@pytest.fixture
def age_tools(tmp_path):
    age, keygen = shutil.which("age"), shutil.which("age-keygen")
    if (not age or not keygen) and os.name == "nt":
        age, keygen = windows_age_tools(tmp_path, ARCHIVE, DIGEST, urlopen)
    if not age or not keygen:
        pytest.fail("Install age and age-keygen (apt install age, brew install age, or the upstream age release).")
    identity = tmp_path / "fixture-identity"
    created = subprocess.run([keygen, "-o", identity], check=True, capture_output=True, text=True)
    try:
        yield age, identity, public_recipient(created.stderr)
    finally:
        identity.unlink(missing_ok=True)


def test_encrypted_snapshot_and_restore_on_two_local_postgres_clusters(
        tmp_path, monkeypatch, database_cluster, independent_target, age_tools):
    source, start_source = database_cluster
    target, start_target = independent_target
    assert source["PGPORT"] != target["PGPORT"]
    installed = shutil.which("pg_dump")
    pg = Path(installed).parent if installed else Path(importlib.util.find_spec("pgserver").origin).parent / "pginstall/bin"
    age, identity, recipient = age_tools
    encrypted = tmp_path / "business.age"
    assets = tmp_path / "source-volume" / "artifacts"
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(assets))
    bind(monkeypatch, source)
    with start_source(), TestClient(create_app()) as api:
        project = api.post("/api/v1/projects", json={"title": "synthetic PG recovery", "goal": "演练恢复业务报告"}).json()
        pid = project["project_id"]
        task = api.post(f"/api/v1/projects/{pid}/plan", json={"tasks": [
            {"title": "verify restored report", "description": "only the synthetic report"}]}).json()["tasks"][0]
        db = Store()
        empty = recovery.export_backup(tmp_path / "before-first-artifact.age", recipient, assets, age=age, pg_bin=pg)
        assert empty["artifact_count"] == 0 and not assets.exists()
        routine = db.insert("routines", {"project_id": pid, "owner_node_id": task["node_id"], "enabled": True})
        schedule = db.insert("schedules", {"routine_id": routine["routine_id"], "project_id": pid, "enabled": True,
            "timezone": "UTC", "quiet_hours": {"enabled": False}})
        run = execute_schedule(schedule["schedule_id"], None, str(uuid4()))
        artifact = db.get("artifacts", run["artifact_id"])
        report = Path(artifact["storage_path"]).read_bytes()
        cursor = db.events(pid)["latest_cursor"]
        markers = ("synthetic-device-binding", "synthetic-mobile-binding", "synthetic-invite")
        db.insert("devices", {"device_id": "test-device", "status": "ACTIVE", "token_hash": markers[0]})
        db.insert("settings", {"setting_id": "mobile-device/id", "revoked": False, "secret_hash": markers[1]})
        db.insert("settings", {"setting_id": "mobile-invite/" + markers[2], "consumed": False})
        original = db.list("settings")
        release = tmp_path / "ceo-release.zip"
        with ZipFile(release, "w") as private_app:
            private_app.writestr("business_server.py", "# synthetic release\n")
        release_hash = hashlib.sha256(release.read_bytes()).hexdigest()
        with pytest.raises(ValueError, match="release"):
            recovery.export_backup(tmp_path / "unapproved.age", recipient, assets, age=age, pg_bin=pg,
                                   release_path=release, release_sha256="0" * 64)
        assert not (tmp_path / "unapproved.age").exists()
        published = recovery.export_backup(encrypted, recipient, assets, age=age, pg_bin=pg,
                                           release_path=release, release_sha256=release_hash)
        with psycopg.connect() as source_db:
            maximum, raw_event = source_db.execute(
                "SELECT cursor,data FROM ceo_agent_kernel.events ORDER BY cursor DESC LIMIT 1").fetchone()
        cutoff = {"snapshot_at":published["snapshot_at"], "event_cursor":maximum,
                  "event_sha256":hashlib.sha256(raw_event.encode("utf-8")).hexdigest()}
        assert published["source_cutoff"] == cutoff
        assert published["release_sha256"] == release_hash
        assert encrypted.read_bytes().startswith(b"age-encryption.org/v1")
        assert published["sha256"] == hashlib.sha256(encrypted.read_bytes()).hexdigest()
        assert db.list("settings") == original and db.get("devices", "test-device")["status"] == "ACTIVE"
        assert db.get("outbox", run["outbox_id"])["status"] == "PENDING"
        with pytest.raises(FileExistsError):
            recovery.export_backup(encrypted, recipient, assets, age=age, pg_bin=pg)
        # Alter a detached synthetic blob; no database or ciphertext may be published for it.
        Path(artifact["storage_path"]).write_bytes(b"changed")
        with pytest.raises(ValueError, match="artifact"):
            recovery.export_backup(tmp_path / "corrupt.age", recipient, assets, age=age, pg_bin=pg)
        assert not (tmp_path / "corrupt.age").exists()
    bind(monkeypatch, target)
    workspace = tmp_path / "restored-volume"
    with start_target():
        old_workspace = tmp_path / "before-first-artifact-restore"
        old = recovery.restore_drill(tmp_path / "before-first-artifact.age", empty["sha256"],
                                     identity, old_workspace, age=age, pg_bin=pg)
        assert old.get("release_sha256") is None and not (old_workspace / "ceo-release.zip").exists()
        with pytest.raises(ValueError, match="digest"):
            recovery.restore_drill(encrypted, "0" * 64, identity, workspace, age=age, pg_bin=pg)
        assert not workspace.exists()
        with pytest.raises(ValueError, match="age decryption"):
            recovery.restore_drill(encrypted, published["sha256"], tmp_path / "missing-key", workspace, age=age, pg_bin=pg)
        assert not workspace.exists()
        restored = recovery.restore_drill(encrypted, published["sha256"], identity, workspace, age=age, pg_bin=pg)
        assert restored["source_cutoff"] == cutoff and restored["source_cutoff_verified"] is True
        assert restored["release_sha256"] == release_hash and (workspace / "ceo-release.zip").read_bytes() == release.read_bytes()
        monkeypatch.setenv("PGDATABASE", restored["database"])
        with psycopg.connect() as read:
            assert read.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        db = Store()
        assert db.get("tasks", task["task_id"])["project_id"] == pid
        assert db.events(pid)["latest_cursor"] == cursor
        artifact_copy = db.get("artifacts", artifact["artifact_id"])
        location = Path(artifact_copy["storage_path"])
        assert location.parent == workspace / "artifacts" and location.read_bytes() == report
        assert db.get("settings", "execution")["enabled"] is False
        assert not db.get("schedules", schedule["schedule_id"])["enabled"]
        assert db.get("outbox", run["outbox_id"])["status"] == "SUPPRESSED"
        assert db.get("devices", "test-device")["status"] == "REVOKED"
        assert db.get("devices", "test-device").get("token_hash") == ""
        assert "secret_hash" not in db.get("settings", "mobile-device/id")
        assert db.get("settings", "mobile-device/id")["revoked"] is True
        assert not any(row["setting_id"].startswith("mobile-invite/") for row in db.list("settings"))
        assert restored["reference_integrity_verified"] and restored["artifact_count"] == 1
        assert restored["snapshot_counts"] == published["snapshot_counts"]
        assert restored["snapshot_counts"]["events"] == cursor and restored["snapshot_counts"]["host_results"] == 0
        print(json.dumps({"scope": "two isolated loopback clusters, two artifact roots, synthetic project",
            "ciphertext_sha256": published["sha256"], "capture_time": published["snapshot_at"],
            "restore_seconds": restored["restore_seconds"], "artifact_sha256": artifact["sha256"],
            "project_id": pid, "task_id": task["task_id"], "event_cursor": cursor, "release_sha256": release_hash,
            "source_unmodified": True, "target_read_only": True, "review_note": "未经人工抽验"}, ensure_ascii=False))


def test_artifact_outside_its_registered_volume_is_never_opened(tmp_path):
    aid = str(uuid4())
    volume = tmp_path / "volume"
    volume.mkdir()
    other = tmp_path / (aid + ".txt")
    other.write_text("isolated synthetic unrelated text")
    with pytest.raises(ValueError, match="outside"):
        recovery.artifact_file(volume, {"artifact_id": aid, "storage_path": str(other)})


def test_note_identity_only_uses_stdin_and_verified_staged_ciphertext(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    encrypted = tmp_path / "original.age"
    encrypted.write_bytes(b"synthetic encrypted payload")
    digest = hashlib.sha256(encrypted.read_bytes()).hexdigest()
    private = "AGE-SECRET-KEY-1" + "Q" * 58
    calls = []
    class Checked(Exception):
        pass
    @contextmanager
    def decoder(command, **options):
        calls.append(command)
        assert command[1:4] == ["-d", "-i", "-"]
        staged = Path(command[4])
        assert staged != encrypted and staged.parent != tmp_path
        assert staged.read_bytes() == encrypted.read_bytes()
        assert options["stdin"] == subprocess.PIPE
        assert private not in str(command) and private not in str(options["env"])
        assert not any(private.encode() in p.read_bytes() for p in staged.parent.iterdir() if p.is_file())
        def communicate(value):
            assert value == (private + "\n").encode("ascii")
            raise Checked
        yield SimpleNamespace(communicate=communicate)
    monkeypatch.setattr(recovery, "process", decoder)
    with pytest.raises(ValueError, match="digest"):
        recovery.restore_drill(encrypted, "0"*64, None, tmp_path/"restored", identity_text=private)
    assert not calls
    with pytest.raises(Checked):
        recovery.restore_drill(encrypted, digest, None, tmp_path/"restored", identity_text=private)
    assert len(calls) == 1 and list(tmp_path.iterdir()) == [encrypted]


def test_note_decryption_rejects_ciphertext_changed_during_staging(tmp_path, monkeypatch):
    encrypted = tmp_path / "original.age"
    encrypted.write_bytes(b"original")
    digest = hashlib.sha256(b"original").hexdigest()
    original_hash = recovery.copy_hash
    def replaced(source, target=None):
        value = original_hash(source, target)
        if target is None:
            encrypted.write_bytes(b"changed")
        return value
    monkeypatch.setattr(recovery, "copy_hash", replaced)
    monkeypatch.setattr(recovery, "process", lambda *a, **k: pytest.fail("changed bytes must never reach age"))
    with pytest.raises(ValueError, match="digest"):
        recovery.restore_drill(encrypted, digest, None, tmp_path/"restored", identity_text="AGE-SECRET-KEY-1"+"Q"*58)
    assert list(tmp_path.iterdir()) == [encrypted]


@pytest.mark.parametrize("identity,text", [(None, None), ("file", "synthetic"), (None, "age-plugin-test"),
                                          (None, "AGE-SECRET-KEY-1"+"Q"*58+"\nsecond line")])
def test_note_identity_rejects_ambiguous_or_non_native_input(tmp_path, monkeypatch, identity, text):
    monkeypatch.setattr(recovery, "process", lambda *a, **k: pytest.fail("invalid identity must not reach age"))
    with pytest.raises(ValueError):
        recovery.restore_drill(tmp_path/"unopened", "0"*64, identity, tmp_path/"restored", identity_text=text)


def test_note_wrong_identity_fails_before_database_restore(tmp_path, monkeypatch, age_tools):
    age, identity, recipient = age_tools
    encrypted = tmp_path / "wrong-key.age"
    subprocess.run([age, "-r", recipient, "-o", encrypted], input=b"test plaintext", check=True, capture_output=True)
    keygen = Path(age).with_name("age-keygen.exe") if os.name == "nt" else shutil.which("age-keygen")
    other = subprocess.run([keygen], check=True, capture_output=True, text=True)
    other_private = next(line for line in other.stdout.splitlines() if line.startswith("AGE-SECRET-KEY-"))
    assert public_recipient(other.stderr) != recipient
    monkeypatch.setattr(recovery.psycopg, "connect", lambda **opts: pytest.fail("wrong key must not open database"))
    with pytest.raises(ValueError, match="age decryption"):
        recovery.restore_drill(encrypted, hashlib.sha256(encrypted.read_bytes()).hexdigest(), None,
                               tmp_path/"restored", age=age, identity_text=other_private)
    assert not (tmp_path/"restored").exists()


def test_real_note_keygen_readback_registers_matching_public_only(tmp_path, monkeypatch, age_tools):
    from scripts import offsite_recovery_key as keys
    age, _, _ = age_tools
    keygen = Path(age).with_name("age-keygen.exe") if os.name == "nt" else Path(shutil.which("age-keygen"))
    monkeypatch.setattr(keys, "ARCHIVE", tmp_path/"tool-cache/bundle.zip")
    monkeypatch.setattr(keys, "keygen_binary", keygen.read_bytes)
    seen = []
    def confirm(private):
        derived = subprocess.run([keygen, "-y"], input=private+"\n", check=True, capture_output=True, text=True)
        seen.append(derived.stdout.strip())
        return private
    project = tmp_path/"project"
    registered = keys.prepare_note(project, confirm)
    assert seen == [registered.read_text("ascii").strip()]
    assert [p for p in project.rglob("*") if p.is_file()] == [registered]
    assert not list((tmp_path/"tool-cache").iterdir())
