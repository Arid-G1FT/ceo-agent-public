"""#6 P0. The owner authorizes an isolated pilot. Costs are settled even on rejection."""
import json
import subprocess
import sys
from datetime import timedelta

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from tests.addendum.plan_case import Pilot


@pytest.fixture
def pilot(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    return Pilot(lab)


def test_disabled_and_ordinary_plans_unchanged(lab, monkeypatch):
    monkeypatch.delenv("CEO_AGENT_PLANNING", raising=False)
    p = Pilot(lab)
    with pytest.raises(HTTPException) as disabled:
        p.start()
    assert disabled.value.status_code == 403
    assert lab.project({"key": "normal"}).tasks
    lab.post(f"/api/v1/projects/{p.pid}/plan", {}, 201)
    assert not any("planning-" in getattr(route, "path", "") for route in lab.client.app.routes)


def test_guarded_draft_cannot_be_planned_by_either_api(pilot):
    p, lab = pilot, pilot.lab
    first = p.start()
    assert first == p.start()
    assert first["stage"] == "BASELINE"
    project = f"/api/v1/projects/{p.pid}"
    lab.post(project + "/plan", {}, 409)
    lab.post(project + "/tasks", {"title": "shortcut"}, 409)
    assert lab.client.patch(project, json={"goal": "changed"}).status_code == 409
    plan = {"nodes": [{"key": "one", "title": "one", "mission": "m", "reason": "r",
                       "profile": "workflow_worker"}],
            "tasks": [{"key": "one", "node": "one", "title": "t", "description": "d"}]}
    lab.post(f"/projects/{p.pid}/plan", plan, 409)
    p.spec["target"] = 1
    with pytest.raises(HTTPException):
        p.start()
    assert lab.db.get("projects", p.pid)["status"] == "DRAFT"
    for table in ("tasks", "responsibility_nodes"):
        assert not lab.db.list(table, "project_id", p.pid)
    with pytest.raises(HTTPException):
        p.book("EXPLORE")
    with pytest.raises(HTTPException):
        p.book("BASELINE", "design")
    p.run("archive", reason="manual rollback")
    lab.post(project + "/plan", {}, 201)
    assert p.view()["stage"] == "ARCHIVED"


def test_enforced_limits_recovery_and_replayed_receipt(pilot):
    p = pilot
    p.spec["budget"].update(requests=2, tokens=1010)
    p.start()
    work = p.book("BASELINE", key="same")
    assert work == p.book("BASELINE", key="same")
    assert work["rights"] == ["read_materials", "submit_planning_reply"]
    assert not {"lease_id", "fencing_token", "permissions", "grant_refs"} & work.keys()
    assert work["reserved_tokens"] == 1000 and work["reply_schema"]["required"]
    with pytest.raises(HTTPException):
        p.book("BASELINE", key="other")
    assert p.view()["budget"]["reserved"] == 1000
    first = p.finish(work, p.base)
    assert p.finish(work, p.base) == first
    assert first["accepted"] and first["stage"] == "EXPLORE"
    with pytest.raises(HTTPException):
        p.finish(work, dict(p.base, summary="rewrite"))
    assert p.view()["budget"] == {"requests": 1, "tokens": 10, "reserved": 0, "cash_micros": 0}
    reply = p.finish(p.book("EXPLORE"), {}, failure=True)
    assert not reply["accepted"] and reply["outcome"] == "FAILED"
    with pytest.raises(HTTPException):
        p.book("EXPLORE")
    assert p.view()["budget"]["tokens"] == 20
    assert p.lab.db.get("projects", p.pid)["status"] == "DRAFT"
    assert "SECRET_RECOMMENDATION" not in json.dumps(p.lab.db.events(p.pid))


def test_only_explicit_offline_authorization(pilot):
    p = pilot
    with pytest.raises(HTTPException):
        p.book("BASELINE")
    for override in ({"mode": "DECLARED"}, {"mode": "METERED"}, {"reviewer": p.ids["lead"]},
                     {"budget": {**p.spec["budget"], "cash_micros": 1}},
                     {"expires_at": (now() - timedelta(seconds=1)).isoformat()},
                     {"experts": [dict(p.spec["experts"][0], sources=["unknown"])]}):
        with pytest.raises((HTTPException, ValueError)):
            p.run("open", spec={**p.spec, **override})
    assert not p.lab.db.list("tasks", "project_id", p.pid)


def test_revocation_expiry_overage_and_close_cannot_erase_debt(pilot, monkeypatch):
    p = pilot
    p.start()
    work = p.book("BASELINE")
    p.run("revoke", reason="stop")
    with pytest.raises(HTTPException):
        p.book("BASELINE", key="call-1")
    with pytest.raises(HTTPException):
        p.run("archive", reason="debt")
    late = p.finish(work, p.base)
    assert not late["accepted"] and late["outcome"] == "REVOKED"
    assert p.view()["budget"]["tokens"] == 10 and not p.view()["baseline"]
    with pytest.raises(HTTPException):
        p.book("BASELINE")
    other = Pilot(p.lab)
    other.start()
    spent = other.finish(other.book("BASELINE"), other.base, spent=1001)
    assert not spent["accepted"] and spent["outcome"] == "OVER_LIMIT"
    assert other.view()["budget"]["tokens"] == 1003
    with pytest.raises(HTTPException):
        other.book("BASELINE")
    expiring = Pilot(p.lab)
    expiring.start()
    ticket = expiring.book("BASELINE")
    monkeypatch.setattr("services.control_plane.planning.now", lambda: now() + timedelta(hours=5))
    assert expiring.finish(ticket, expiring.base)["outcome"] == "EXPIRED"
    with pytest.raises(HTTPException):
        expiring.book("BASELINE")


def test_local_owner_cli_and_off_switch_retain_archive(pilot, monkeypatch):
    p = pilot
    command = [sys.executable, "-B", "-m", "services.control_plane.organization", "planning-open"]
    res = subprocess.run(command, input=json.dumps({"pid": p.pid, "spec": p.spec}), text=True,
                         encoding="utf8", capture_output=True, timeout=20)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["stage"] == "BASELINE"
    p.do("BASELINE", p.base)
    monkeypatch.setenv("CEO_AGENT_PLANNING", "0")
    with pytest.raises(HTTPException):
        p.book("EXPLORE")
    assert p.view()["baseline"]["summary"] == p.base["summary"]
    p.lab.post(f"/api/v1/projects/{p.pid}/plan", {}, 409)
