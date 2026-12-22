"""Exercise the production factory with isolated storage and disposable keys."""
import hashlib
import logging
import secrets

import pytest
from fastapi.testclient import TestClient

from services.control_plane.railway import create_cloud_app


@pytest.fixture
def owner(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("CEO_AGENT_ADMIN_KEY_SHA256", hashlib.sha256(key.encode()).hexdigest())
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "kernel.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    return key


@pytest.mark.parametrize("digest", ["", "broken"])
def test_no_admin_configuration_fails_before_startup(monkeypatch, tmp_path, digest):
    monkeypatch.setenv("CEO_AGENT_ADMIN_KEY_SHA256", digest)
    database = tmp_path / "unopened.sqlite3"
    monkeypatch.setenv("CEO_AGENT_DB", str(database))
    with pytest.raises(RuntimeError, match="CEO_AGENT_ADMIN_KEY_SHA256"):
        create_cloud_app()
    assert not database.exists()


def test_cloud_auth_and_redacted_audit(owner, caplog):
    headers = {"Authorization": "Bearer " + owner}
    wrong = secrets.token_urlsafe(30)
    caplog.set_level(logging.INFO, logger="ceo.cloud.access")
    with TestClient(create_cloud_app()) as client:
        assert client.get("/health").json()["status"] == "ok"
        for supplied in ({}, {"Authorization": "Bearer " + wrong}, {"X-Device-Token": wrong}):
            response = client.get("/api/v1/projects", headers=supplied)
            assert response.status_code == 401
            assert response.json() == {"detail": "Authentication required"}
        assert client.post("/api/v1/identity/devices", json={"name": "unpaired"}).status_code == 401
        assert client.get("/docs").status_code == 401
        assert client.get("/api/v1/projects", headers=headers).status_code == 200
        assert client.get("/api/v1/system/status", headers=headers).json()["execution_enabled"] is False
        # Host commands are admitted through the operator's authenticated, scoped channel.
        denied = client.post("/api/v2/host/results", headers={**headers, "X-Operator-Scope": wrong}, json={})
        assert denied.status_code == 403
    audit = "\n".join(r.getMessage() for r in caplog.records if r.name == "ceo.cloud.access")
    for decision in ("unauthenticated", "authorized", "scope_required"):
        assert decision in audit
    assert owner not in audit and wrong not in audit


@pytest.mark.parametrize("operation", ["approve", "reject"])
def test_owner_decision_uses_the_existing_kernel_route(owner, operation):
    with TestClient(create_cloud_app()) as client:
        response = client.post(f"/api/v1/decisions/missing/{operation}",
                               headers={"Authorization": "Bearer " + owner}, json={})
    assert response.status_code == 404


def test_project_pause_resume_requires_owner_and_preserves_execution_gate(owner):
    from services.control_plane.store import Store

    project = "bbebc446-4272-46a3-a399-2f646e2e58c0"
    headers = {"Authorization": "Bearer " + owner}
    with TestClient(create_cloud_app()) as client:
        Store().insert("projects", {"project_id": project, "status": "ACTIVE", "goal": "test"})
        for operation, expected in (("pause", "PAUSED"), ("resume", "ACTIVE")):
            url = f"/api/v1/projects/{project}/{operation}"
            assert client.post(url).status_code == 401
            response = client.post(url, headers=headers)
            assert response.status_code == 200
            assert response.json()["status"] == expected
        assert client.get("/api/v1/system/status", headers=headers).json()["execution_enabled"] is False
