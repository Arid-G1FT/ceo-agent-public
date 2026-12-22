"""DF2B: the operator must never initialize an absent cloud business schema."""
import json
from pathlib import Path
import sys

import psycopg
import pytest

from services.control_plane.store import Store
from test_cloud_business_store import database_cluster, postgres
from test_cloud_business_release import load


def test_existing_only_mode_cannot_fall_back_to_sqlite(tmp_path, monkeypatch):
    destination = tmp_path / "must-not-create.sqlite3"
    monkeypatch.setenv("CEO_AGENT_DB_EXISTING_ONLY", "1")
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CEO_AGENT_DB", str(destination))
    with pytest.raises(RuntimeError, match="postgres"):
        Store()
    assert not destination.exists()


def test_existing_only_store_refuses_missing_schema_on_every_connection(postgres, monkeypatch):
    with postgres():
        monkeypatch.setenv("CEO_AGENT_DB_EXISTING_ONLY", "1")
        with pytest.raises(RuntimeError, match="existing"):
            Store()
        with psycopg.connect() as connection:
            assert connection.execute("SELECT to_regclass('ceo_agent_kernel.schema_v1')").fetchone() == (None,)
        monkeypatch.delenv("CEO_AGENT_DB_EXISTING_ONLY")
        assert Store().backend == "postgres"  # Ordinary application initialization is preserved.
        monkeypatch.setenv("CEO_AGENT_DB_EXISTING_ONLY", "1")
        assert Store().backend == "postgres"
        with psycopg.connect() as connection:
            connection.execute("DROP TABLE ceo_agent_kernel.schema_v1")  # Owned isolated test cluster only.
        with pytest.raises(RuntimeError, match="existing"):
            Store()
        with psycopg.connect() as connection:
            assert connection.execute("SELECT to_regclass('ceo_agent_kernel.schema_v1')").fetchone() == (None,)


def test_release_descriptor_binds_verified_directory_and_cannot_be_overwritten(tmp_path):
    from scripts.master_railway_business import write_release_descriptor
    release = tmp_path / "ceo-release-fixture123"
    release.mkdir()
    deployment = "00000000-0000-4000-8000-000000000001"
    write_release_descriptor(release, "a" * 64, deployment)
    record = json.loads((release / ".deerflow-release.json").read_text("utf-8"))
    assert record == {"schema_version": "deerflow-release/v1", "release_sha256": "a" * 64,
                      "deployment_id": deployment, "release_dir": str(release.resolve()),
                      "python_executable": sys.executable}
    with pytest.raises(FileExistsError):
        write_release_descriptor(release, "b" * 64, deployment)
    assert json.loads((release / ".deerflow-release.json").read_text("utf-8")) == record


def test_staged_release_includes_the_scoped_operator_and_wire_contract(tmp_path):
    package = load("package")
    destination = tmp_path / "staged"
    package.stage(destination)
    root = Path(__file__).resolve().parents[1]
    for filename in ("deerflow_operator.py", "deerflow_channel.py", "deerflow_stdio.py"):
        assert (destination / filename).is_file(), filename
        assert (destination / filename).read_bytes() == (root / "deploy/cloud-business" / filename).read_bytes()
    assert (destination / "packages/contracts/deerflow_channel.py").read_bytes() == (
        root / "packages/contracts/deerflow_channel.py").read_bytes()
