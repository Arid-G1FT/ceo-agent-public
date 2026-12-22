from datetime import date
import importlib
import json
from pathlib import Path

import pytest

from scripts import master_railway_business as launcher


def test_only_the_backup_process_receives_dedicated_destination_references():
    env = {"CEO_RELEASE_BUCKET": "release", "AWS_SECRET_ACCESS_KEY": "synthetic-source-only",
           "CEO_OFFSITE_BUCKET": "recovery", "CEO_OFFSITE_ENDPOINT": "https://example.storageapi.dev",
           "CEO_OFFSITE_REGION": "auto", "CEO_OFFSITE_ACCESS_KEY_ID": "synthetic-destination",
           "CEO_OFFSITE_SECRET_ACCESS_KEY": "synthetic-destination-only", "DEEPSEEK_API_KEY": "synthetic"}
    assert launcher.offsite_environment(env) is None
    recipient = "age1" + "q" * 58
    env["CEO_OFFSITE_RECIPIENT"] = recipient
    backup = launcher.offsite_environment(env)
    assert backup["AWS_SECRET_ACCESS_KEY"] == "synthetic-destination-only"
    assert backup["CEO_OFFSITE_RECIPIENT"] == recipient
    assert not set(backup).intersection({"CEO_RELEASE_BUCKET", "DEEPSEEK_API_KEY", "CEO_AGENT_OFFLINE_WINDOW_UTC"})
    assert not set(launcher.application_environment(env)).intersection(
        {"CEO_OFFSITE_RECIPIENT", "CEO_OFFSITE_BUCKET", "AWS_SECRET_ACCESS_KEY"})
    with pytest.raises(ValueError):
        launcher.offsite_environment({**env, "CEO_OFFSITE_BUCKET": "release"})
    with pytest.raises(ValueError):
        launcher.offsite_environment({**env, "CEO_OFFSITE_ACCESS_KEY_ID": ""})


def test_daily_export_reuses_original_ciphertext_after_interrupted_upload(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy/cloud-business"))
    daily = importlib.import_module("offsite_daily")
    day = date(2026, 11, 18)
    encrypted = b"synthetic encrypted transfer fixture"
    captures, puts = [], []
    def export(path):
        captures.append(path)
        path.write_bytes(encrypted)
        return {"snapshot_at": "2026-11-18T00:05:00Z", "sha256": "a" * 64, "bytes": len(encrypted)}
    def publish(path, receipt):
        assert path.read_bytes() == encrypted
        puts.append(receipt)
        if len(puts) == 1:
            raise OSError("interrupted")
        return {"key": "ceo-pg/v1/test", "remote_sha256": receipt["sha256"], "created": True}
    with pytest.raises(OSError):
        daily.back_up_day(tmp_path, day, export, publish)
    saved = daily.back_up_day(tmp_path, day, export, publish)
    assert saved["remote_sha256"] == "a" * 64
    assert daily.back_up_day(tmp_path, day, export, publish) == saved
    assert len(captures) == 1 and len(puts) == 2


def test_pending_dates_survive_restart_and_midnight(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy/cloud-business"))
    daily = importlib.import_module("offsite_daily")
    for name in ("2026-11-16", "2026-11-17", "2026-11-18", "writer.lock"):
        if name.endswith(".lock"):
            (tmp_path / name).touch()
        else:
            (tmp_path / name).mkdir()
            (tmp_path / name / "capture.json").write_text("{}")
    (tmp_path / "2026-11-16" / "remote.json").write_text("{}")
    day = date(2026, 11, 18)
    assert daily.pending_days(tmp_path, day) == [day, date(2026, 11, 17)]


def test_today_capture_failure_does_not_starve_the_previous_encrypted_snapshot(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy/cloud-business"))
    daily = importlib.import_module("offsite_daily")
    previous = tmp_path / "2026-11-17"
    previous.mkdir()
    (previous / "capture.json").write_text("{}")
    (previous / "snapshot.age").write_bytes(b"fixture")
    def broken(path):
        raise OSError("source not ready")
    results, errors = daily.attempt_days(tmp_path, date(2026, 11, 18), broken, lambda *args: {"restored": True})
    assert results == [(date(2026, 11, 17), {"restored": True})]
    assert errors == [(date(2026, 11, 18), "OSError")]


@pytest.fixture
def daily(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy/cloud-business"))
    return importlib.import_module("offsite_daily")


def test_capture_belongs_to_actual_database_snapshot_day_after_midnight(tmp_path, daily):
    previous = date(2026, 11, 18)
    actual = date(2026, 11, 19)
    calls = []
    def capture(path):
        path.write_bytes(b"fixture")
        calls.append("capture")
        return {"sha256": "a" * 64, "snapshot_at": "2026-11-19T00:00:03+00:00"}
    def upload(path, meta):
        calls.append("upload")
        assert path.parent.name == actual.isoformat()
        return {"snapshot_at": meta["snapshot_at"], "remote_sha256": meta["sha256"]}
    results, errors = daily.attempt_days(tmp_path, previous, capture, upload)
    assert [d for d, _ in results] == [actual]
    assert errors == [(previous, "SnapshotDayMissed")]
    assert not (tmp_path / previous.isoformat()).exists()
    assert (tmp_path / actual.isoformat() / "remote.json").is_file()
    assert daily.attempt_days(tmp_path, actual, capture, upload) == (results, [])
    assert calls == ["capture", "upload"]


def test_bindings_isolate_rotation_and_refuse_unattributed_history(tmp_path, daily):
    endpoint = "https://backup.storageapi.dev"
    first = daily.backup_binding("approved-bucket", endpoint, "recipient-A")
    assert first == daily.backup_binding("approved-bucket", endpoint.upper() + ":443/", "recipient-A")
    other_bucket = daily.backup_binding("another-bucket", endpoint, "recipient-A")
    other_host = daily.backup_binding("approved-bucket", "https://second.storageapi.dev", "recipient-A")
    other_key = daily.backup_binding("approved-bucket", endpoint, "recipient-B")
    assert first["destination_sha256"] not in (other_bucket["destination_sha256"], other_host["destination_sha256"])
    assert first["recipient_sha256"] != other_key["recipient_sha256"]
    assert "recipient-A" not in json.dumps(first) and "approved-bucket" not in json.dumps(first)
    day = date(2026, 11, 18)
    calls = []
    def capture(path):
        calls.append("capture")
        path.write_bytes(b"synthetic")
        return {"sha256": "b" * 64, "snapshot_at": "2026-11-18T12:00:00Z"}
    def upload(path, meta):
        calls.append("upload")
        return {"remote_sha256": meta["sha256"], "snapshot_at": meta["snapshot_at"]}
    old = tmp_path / day.isoformat()
    old.mkdir()
    (old / "remote.json").write_text('{"legacy":true}')
    for binding in (first, other_bucket, other_key):
        queue = daily.bound_queue(tmp_path, binding)
        receipt = daily.back_up_day(queue, day, capture, upload, binding=binding)
        for name in ("capture.json", "remote.json"):
            stored = json.loads((queue / day.isoformat() / name).read_text())
            assert stored["binding"] == binding
        assert receipt["binding"] == binding
        with pytest.raises(ValueError, match="binding"):
            daily.back_up_day(queue, day, capture, upload, binding=other_host)
    assert calls == ["capture", "upload"] * 3
    assert json.loads((old / "remote.json").read_text()) == {"legacy": True}


def test_old_pending_ciphertext_cannot_go_to_new_destination(tmp_path, daily):
    first = daily.backup_binding("a", "https://a.storageapi.dev", "recipient")
    second = daily.backup_binding("b", "https://b.storageapi.dev", "recipient")
    day = date(2026, 11, 18)
    slot = tmp_path / day.isoformat()
    slot.mkdir()
    (slot / "snapshot.age").write_bytes(b"already-encrypted")
    def forbidden(*args):
        pytest.fail("refused snapshot was captured or uploaded")
    for metadata in ({}, {"binding": first}):
        (slot / "capture.json").write_text(json.dumps(metadata))
        with pytest.raises(ValueError, match="binding"):
            daily.back_up_day(tmp_path, day, forbidden, forbidden, binding=second)
    assert (slot / "snapshot.age").read_bytes() == b"already-encrypted"


def test_rotated_recipient_reports_older_unuploaded_snapshot_without_opening_it(tmp_path, daily):
    old = daily.bound_queue(tmp_path, daily.backup_binding("b", "https://a.storageapi.dev", "old"))
    new = daily.bound_queue(tmp_path, daily.backup_binding("b", "https://a.storageapi.dev", "new"))
    for day in ("2026-11-16", "2026-11-17"):
        slot = old / day
        slot.mkdir()
        (slot / "capture.json").write_text("{}")
    (old / "2026-11-16" / "remote.json").write_text("{}")
    assert daily.held_previous_days(tmp_path, new) == [date(2026, 11, 17)]
    assert daily.held_previous_days(tmp_path, old) == []


def test_bad_historical_day_cannot_interrupt_the_valid_queue(tmp_path, daily):
    for name in ("2026-99-99", "2026-11-17"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "capture.json").write_text("{}")
    today = date(2026, 11, 18)
    assert daily.pending_days(tmp_path, today) == [today, date(2026, 11, 17)]


def test_flag_enables_only_the_fixed_transport_probe():
    env = {"CEO_OFFSITE_PREFLIGHT": "1", "CEO_RELEASE_BUCKET": "source", "CEO_OFFSITE_BUCKET": "dest",
           "CEO_OFFSITE_REGION": "auto", "CEO_OFFSITE_ENDPOINT": "https://example.storageapi.dev",
           "CEO_OFFSITE_ACCESS_KEY_ID": "synthetic", "CEO_OFFSITE_SECRET_ACCESS_KEY": "synthetic"}
    probe = launcher.offsite_environment(env)
    assert probe["CEO_OFFSITE_PREFLIGHT"] == "1" and "CEO_OFFSITE_RECIPIENT" not in probe


def test_weekly_sample_checks_an_earlier_local_capture_and_retries_failures(tmp_path, daily):
    day = date(2026, 11, 18)
    binding = daily.backup_binding("a", "https://a.storageapi.dev", "recipient")
    queue = daily.bound_queue(tmp_path, binding)
    calls = []
    def capture(path):
        path.write_bytes(b"fixture")
        return {"format": "ceo-pg-backup/v1", "sha256": "a"*64, "snapshot_at": "2026-11-18T01:00:00Z"}
    def upload(path, meta):
        return {"snapshot_at": meta["snapshot_at"], "remote_sha256": meta["sha256"]}
    daily.back_up_day(queue, day, capture, upload, binding=binding)
    def verify(meta):
        assert meta["binding"] == binding and meta["sha256"] == "a"*64
        calls.append(meta["snapshot_at"])
        if len(calls) == 1:
            raise ValueError("remote digest mismatch")
        return {"remote_sha256": meta["sha256"], "snapshot_at": meta["snapshot_at"]}
    assert daily.weekly_sample(queue, day, binding, verify) is None
    with pytest.raises(ValueError, match="digest"):
        daily.weekly_sample(queue, date(2026, 11, 19), binding, verify)
    checked = daily.weekly_sample(queue, date(2026, 11, 19), binding, verify)
    assert checked["remote_sha256"] == "a"*64
    assert daily.weekly_sample(queue, date(2026, 11, 22), binding, verify) is None
    assert daily.weekly_sample(queue, date(2026, 11, 23), binding, verify)["snapshot_at"] == calls[0]
    assert len(calls) == 3


def test_weekly_failure_retries_the_same_snapshot_when_old_uploads_catch_up(tmp_path, daily):
    day = date(2026, 11, 23)
    binding = daily.backup_binding("a", "https://a.storageapi.dev", "recipient")
    queue = daily.bound_queue(tmp_path, binding)
    def archived(dom):
        slot = queue / f"2026-11-{dom}"
        slot.mkdir()
        (slot / "capture.json").write_text(json.dumps({"format":"ceo-pg-backup/v1",
            "snapshot_at": f"{slot.name}T01:00:00Z", "binding": binding}))
        (slot / "remote.json").write_text("{}")
    archived(19)
    observed = []
    def corrupt(meta):
        observed.append(meta["snapshot_at"])
        raise ValueError("remote digest mismatch")
    with pytest.raises(ValueError):
        daily.weekly_sample(queue, day, binding, corrupt)
    archived(16)
    archived(17)
    archived(18)
    with pytest.raises(ValueError):
        daily.weekly_sample(queue, day, binding, corrupt)
    assert observed == ["2026-11-19T01:00:00Z"] * 2
