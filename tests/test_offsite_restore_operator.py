from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from scripts import offsite_restore_operator as op


def receipt(snapshot, digest, release, recipient, deployment):
    return {"state":"verified", "deployment_id":deployment, "snapshot_at":snapshot.isoformat(),
            "remote_sha256":digest, "release_sha256":release, "bytes":1000,
            "key":f"ceo-pg/v1/{snapshot:%Y/%m/%d}/{digest}.age",
            "bucket_name_sha256":op.DEST_SHA, "binding":{"recipient_sha256":sha256(recipient.encode()).hexdigest(),
            "destination_sha256":"f"*64}, "review_note":"未经人工抽验"}


def test_receipt_requires_cloud_business_object_and_machine_owner_binding():
    deployment = str(uuid4())
    recipient = "age1" + "q"*58
    row = receipt(datetime.now(timezone.utc), "a"*64, "b"*64, recipient, deployment)
    assert op.verified_receipt(row, deployment, recipient)["key"] == row["key"]
    for change in ({"state":"preflight"}, {"key":row["key"].replace("ceo-pg","preflight")},
                   {"bucket_name_sha256":"0"*64}, {"business_backup":False},
                   {"binding":dict(row["binding"], recipient_sha256="c"*64)}):
        with pytest.raises(ValueError):
            op.verified_receipt({**row, **change}, deployment, recipient)


def test_sha_checked_data_file_must_match_receipt_before_starting_a_drill(tmp_path):
    archive = tmp_path / "input.age"
    archive.write_bytes(b"age-encryption.org/v1\n" + b"demo")
    params = {"remote_sha256":sha256(archive.read_bytes()).hexdigest(), "bytes":archive.stat().st_size}
    op.verify_ciphertext(archive, params)
    with pytest.raises(ValueError):
        op.verify_ciphertext(archive, dict(params, remote_sha256="0"*64))


def test_offline_receipt_reuses_only_an_independently_fetched_matching_record(tmp_path):
    deployment = str(uuid4())
    recipient = "age1" + "q"*58
    row = receipt(datetime.now(timezone.utc), "a"*64, "b"*64, recipient, deployment)
    cache = tmp_path/"receipts"
    live, via = op.available_receipt(recipient, cache, lambda _:op.verified_receipt(row, deployment, recipient))
    assert via == "railway_logs"
    def offline(_):
        raise RuntimeError("source offline")
    replay, via = op.available_receipt(recipient, cache, offline)
    assert via == "previously_verified_railway_log" and live == replay
    with pytest.raises(RuntimeError, match="source offline"):
        op.available_receipt("age1"+"p"*58, cache, offline)


@pytest.mark.parametrize("custody", ["file", "note"])
def test_real_age_pg_and_frozen_core_api_in_separate_private_cluster(
        tmp_path, monkeypatch, operator_database_cluster, age_tools, custody):
    import json
    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app
    from services.control_plane.routines import execute_schedule
    from services.control_plane.store import Store
    from scripts.master_railway_business import package
    from test_pg_offsite_recovery import bind, recovery

    source, start = operator_database_cluster
    bind(monkeypatch, source)
    source_assets = tmp_path / "source-artifacts"
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(source_assets))
    age, identity, recipient = age_tools
    pg = op.postgres_tools()
    target_release = tmp_path / "release-source"
    package(target_release)
    original, = target_release.glob("*.zip")
    archive = tmp_path / "ceo-release.zip"
    archive.write_bytes(original.read_bytes())
    release = sha256(archive.read_bytes()).hexdigest()
    encrypted = tmp_path / "snapshot.age"
    with start():
        client = TestClient(create_app())
        pr = client.post("/api/v1/projects", json={"title":"drill", "goal":"verify",
            "metadata":{"fixture":"ceo-agent-cloud-business-v1"}}).json()
        pid = pr["project_id"]
        task = client.post(f"/api/v1/projects/{pid}/plan", json={"tasks":[{"title":"read"}]}).json()["tasks"][0]
        db = Store()
        routine = db.insert("routines", {"project_id":pid, "owner_node_id":task["node_id"], "enabled":True})
        sched = db.insert("schedules", {"project_id":pid, "routine_id":routine["routine_id"], "enabled":True,
                                       "quiet_hours":{"enabled":False},"timezone":"UTC"})
        run = execute_schedule(sched["schedule_id"], None, str(uuid4()))
        meta = db.get("artifacts", run["artifact_id"])
        backup = recovery.export_backup(encrypted, recipient, source_assets, age=age, pg_bin=pg,
                                        release_path=archive, release_sha256=release)
    expected = {"project_id":pid,"task_id":task["task_id"],"artifact_id":run["artifact_id"],
                "run_id":run["run_id"], "report_sha256":meta["sha256"]}
    row = receipt(datetime.fromisoformat(backup["snapshot_at"]), backup["sha256"], release, recipient, str(uuid4()))
    row.update(bytes=backup["bytes"], source_cutoff=backup["source_cutoff"])
    from time import monotonic
    incident = monotonic()
    private = next(line for line in identity.read_text("ascii").splitlines() if line.startswith("AGE-SECRET-KEY-"))
    extra = {"identity_text":private} if custody == "note" else {}
    result = op.drill(encrypted, identity if custody == "file" else None, row, expected,
                      tmp_path/"isolated", pg=pg, age=age,
                      fresh_runtime=True, incident_clock=incident, **extra)
    assert result["http_routes_verified"] == 4 and result["database_read_only"]
    assert result["release_sha256"] == release and result["report_sha256"] == meta["sha256"]
    assert result["source_cutoff_verified"] and result["source_cutoff"] == row["source_cutoff"]
    assert result["fresh_runtime"] and round(result["elapsed_to_core_http_seconds"], 3) >= result["preparation_and_restore_seconds"]
    assert (tmp_path/"isolated/fresh-site/fastapi/__init__.py").is_file()
    assert 0 < result["restore_and_api_seconds"] <= result["preparation_and_restore_seconds"]
    assert result["service_rto_seconds"] is None and result["business_rpo_seconds"] is None
    if custody == "note":
        private_bytes = extra["identity_text"].encode("ascii")
        assert private_bytes not in json.dumps(result).encode("ascii")
        assert not any(private_bytes in file.read_bytes() for file in (tmp_path/"isolated").rglob("*") if file.is_file())
    with pytest.raises(FileExistsError):
        op.drill(encrypted, identity, row, expected, tmp_path/"isolated", pg=pg, age=age)
    print(json.dumps({"scope":"synthetic local owner rehearsal", **result}, ensure_ascii=False))


from test_cloud_business_store import database_cluster
from test_pg_offsite_recovery import age_tools


@pytest.fixture
def operator_database_cluster(tmp_path_factory):
    # Each custody mode must export only its own synthetic records and artifact volume.
    return database_cluster.__wrapped__(tmp_path_factory)
