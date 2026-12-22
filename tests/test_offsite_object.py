from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
from pathlib import Path

import pytest
from types import SimpleNamespace
import sys

@pytest.fixture
def transport():
    path = Path(__file__).resolve().parents[1] / "deploy/cloud-business/offsite_object.py"
    spec = spec_from_file_location("offsite_object", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Duplicate(Exception):
    response = {"ResponseMetadata": {"HTTPStatusCode": 412}}


class Bucket:
    def __init__(self):
        self.stored = None
        self.puts = 0

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch, ContentLength, ContentType, Metadata):
        assert IfNoneMatch == "*" and ContentType == "application/octet-stream"
        if self.stored is not None:
            raise Duplicate()
        data = Body.read()
        assert ContentLength == len(data)
        self.stored = (Bucket, Key, data, Metadata)
        self.puts += 1

    def get_object(self, *, Bucket, Key):
        bucket, key, data, meta = self.stored
        assert (bucket, key) == (Bucket, Key)
        return {"Body": BytesIO(data), "ContentLength": len(data), "Metadata": meta}


def test_encrypted_object_is_write_once_and_read_back_by_hash(tmp_path, transport):
    publish = transport.publish
    encrypted = tmp_path / "snapshot.age"
    data = b"age-encryption.org/v1\nfixture for the transport only"
    encrypted.write_bytes(data)
    receipt = {"format": "ceo-pg-backup/v1", "snapshot_at": "2026-11-18T11:03:00+00:00",
               "sha256": sha256(data).hexdigest(), "bytes": len(data)}
    bucket = Bucket()
    first = publish(bucket, "private-backup-fixture", encrypted, receipt)
    assert first["created"] and first["remote_sha256"] == receipt["sha256"]
    assert first["key"].endswith(receipt["sha256"] + ".age")
    replay = publish(bucket, "private-backup-fixture", encrypted, receipt)
    assert not replay["created"] and bucket.puts == 1
    name, key, _, meta = bucket.stored
    bucket.stored = (name, key, b"x" * len(data), meta)
    with pytest.raises(ValueError, match="remote"):
        publish(bucket, "private-backup-fixture", encrypted, receipt)


def test_failed_integrity_never_uploads_local_cleartext_or_changed_bytes(tmp_path, transport):
    publish = transport.publish
    bucket = Bucket()
    path = tmp_path / "backup.age"
    for content, digest in ((b"clear database", None), (b"age-encryption.org/v1\nsample", "0" * 64)):
        path.write_bytes(content)
        with pytest.raises(ValueError):
            publish(bucket, "test", path, {"format": "ceo-pg-backup/v1", "snapshot_at": "2026-11-18T11:03:00Z",
                    "sha256": digest or sha256(content).hexdigest(), "bytes": len(content)})
    assert bucket.stored is None


def test_historical_check_reads_without_writing_and_keeps_capture_release(tmp_path, transport):
    bucket = Bucket()
    ciphertext = tmp_path / "snapshot.age"
    ciphertext.write_bytes(b"age-encryption.org/v1\narchived encrypted fixture")
    meta = {"format": "ceo-pg-backup/v1", "snapshot_at": "2026-11-16T10:00:00Z",
            "sha256": sha256(ciphertext.read_bytes()).hexdigest(), "bytes": ciphertext.stat().st_size,
            "release_sha256": "a" * 64}
    published = transport.publish(bucket, "california-fixture", ciphertext, meta)
    assert published["bucket_name_sha256"] == sha256(b"california-fixture").hexdigest()
    assert published["release_sha256"] == meta["release_sha256"]
    def reject_write(**kwargs):
        pytest.fail("historical integrity check issued a write")
    bucket.put_object = reject_write
    checked = transport.verify_stored(bucket, "california-fixture", meta)
    assert checked["key"] == published["key"] and checked["remote_sha256"] == meta["sha256"]
    name, key, data, metadata = bucket.stored
    bucket.stored = (name, key, data[:-1] + b"!", metadata)
    with pytest.raises(ValueError, match="digest"):
        transport.verify_stored(bucket, name, meta)


def test_transport_canary_keeps_its_own_prefix_and_cannot_be_counted_as_a_backup(tmp_path, transport):
    bucket = Bucket()
    obs = transport.transport_probe(bucket, "fixture", tmp_path)
    assert obs["key"].startswith("preflight/") and obs["created"] and not obs["replay_created"]
    assert obs["remote_sha256"] == "4f07e2181526e87a5af56e76dc49ba2ce7f1b6d55b965cadfce256827e30b597"
    assert obs["business_backup"] is False and bucket.puts == 1


def test_backup_cutoff_contains_only_the_capture_event_digest(tmp_path, transport):
    path = tmp_path / "capture.age"
    path.write_bytes(b"age-encryption.org/v1\nfixture")
    timestamp = "2026-11-18T11:03:00+00:00"
    cutoff = {"snapshot_at": timestamp, "event_cursor": 7, "event_sha256": "1" * 64}
    meta = {"format": "ceo-pg-backup/v1", "snapshot_at": timestamp, "sha256": sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size, "source_cutoff": cutoff}
    assert transport.publish(Bucket(), "fixture", path, meta)["source_cutoff"] == cutoff
    for bad in ({"event_cursor": 0}, {"event_sha256": "unexpected"}, {"snapshot_at": "2026-11-18T11:00:00Z"},
                {"event_data": "must never be logged"}):
        target = Bucket()
        with pytest.raises(ValueError, match="cutoff"):
            transport.publish(target, "fixture", path, {**meta, "source_cutoff": {**cutoff, **bad}})
        assert target.stored is None


def test_business_upload_uses_only_the_region_verified_destination(monkeypatch, transport):
    args = {"CEO_OFFSITE_ENDPOINT": "https://example.storageapi.dev", "AWS_ACCESS_KEY_ID": "synthetic",
            "AWS_SECRET_ACCESS_KEY": "synthetic", "AWS_DEFAULT_REGION": "auto", "CEO_OFFSITE_BUCKET": "other"}
    for name, value in args.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda *a, **kw: object()))
    assert transport.APPROVED_BUCKET_SHA256 == "510e062a8535247affc36841541f30eb9cb361477fe8029fa52009737422a853"
    monkeypatch.setattr(transport, "APPROVED_BUCKET_SHA256", sha256(b"dedicated-fixture").hexdigest())
    with pytest.raises(ValueError, match="bucket identity"):
        transport.destination()
    monkeypatch.setenv("CEO_OFFSITE_BUCKET", "dedicated-fixture")
    assert transport.destination()[1] == "dedicated-fixture"
