"""Trusted control commands are local and return only owner-safe receipts."""
import json
import secrets
import subprocess
import sys

import pytest
from fastapi import HTTPException


def test_private_commands_are_reachable_without_accepting_credentials_in_arguments(lab, monkeypatch):
    from services.control_plane import organization
    p = lab.project({"key": "limited"})
    credential = secrets.token_urlsafe(32)
    monkeypatch.setattr(organization, "getpass", lambda *_: credential)
    request = dict(pid=p.id, kind="dot", scopes=["read", "dispatch", "remind"])
    with pytest.raises(ValueError):
        organization.run("secretary-bind", {**request, "credential": "do-not-pass-in-json"})
    result = organization.run("secretary-bind", request)
    assert credential not in json.dumps(result) and "credential_hash" not in result
    conn = {"pid": p.id, "connection_id": result["connection_id"]}
    receipt = organization.run("secretary-transfer", {**conn, "expected_epoch": 0})
    assert receipt["epoch"] == 1
    organization.run("secretary-revoke", conn)
    with pytest.raises(HTTPException):
        organization.run("secretary-transfer", {**conn, "expected_epoch": 1})
    assert not any("/organization" in route.path for route in lab.client.app.routes if hasattr(route, "path"))
    with pytest.raises(ValueError):
        organization.run("approve-anything", {})


def test_cli_preserves_current_contract_and_writes_only_named_owner_action(lab):
    p = lab.project({"key": "limited"})
    body = {"task_id": p.tasks["limited"], "expected_version": 1, "spec": {"tools": ["text"]}}
    def run(data):
        return subprocess.run([sys.executable, "-B", "-m", "services.control_plane.organization", "charter-amend"],
                              input=json.dumps(data), encoding="utf8", capture_output=True, timeout=15)
    result = run(body)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["charter_version"] == 2
    assert run(body).returncode != 0
    work = lab.claim(p.tasks["limited"], lab.cap("owner"))
    assert work["charter"]["rules"]["tools"] == ["text"]
    wrong = run({"spec": "raw-user-input-should-not-echo"})
    assert wrong.returncode != 0 and "raw-user-input-should-not-echo" not in (wrong.stdout + wrong.stderr)


def test_owner_native_claim_and_status_never_expose_lease_or_reply(lab):
    from services.control_plane import organization
    p = lab.project({"key": "native", "charter": {"network": "host_policy", "harness": "codex"}})
    receipt = organization.run("native-claim", {"task_id": p.tasks["native"], "harness": "codex",
                               "version": "test", "model": "test", "key": "first"})
    aid = receipt["attempt_id"]
    assert not {"lease_id", "fencing_token", "native_reply"} & set(receipt)
    assert organization.run("native-status", {"attempt_id": aid})["runs"] == []
    with pytest.raises(HTTPException):
        organization.run("native-execute", {"attempt_id": aid, "executable": sys.executable, "key": "x",
                                              "approved": True})
    assert not lab.db.get("host_work_orders", aid).get("native_runs")
