from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from services.control_plane import owner_return, owner_runtime
from tests.addendum.test_direct_drafts import chat


@pytest.fixture
def held(chat, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(owner_return, "windows_interactive_file_owner", lambda path, **kw: True)
    chat.triage()
    chat.answer(chat.p.triage())
    proposal = chat.propose()
    proposal["tasks"][0]["acceptance"] = ["比较多方反馈后发布到外部渠道"]
    state = chat.answer(proposal)
    assert state["stage"] == "NEEDS_OWNER"
    return owner_return.inspect(chat.pid)


def test_owner_return_reuses_audited_rewrite_and_independent_review(chat, held):
    assert held.project_id == chat.pid and held.version == chat.state["returnable_proposal"]
    assert owner_return.confirm(held, "只需要核对本地草案，不对外发布", held.confirmation) == {"stage": "PROPOSE"}
    events = chat.lab.db.events(chat.pid)["items"]
    assert sum(row["event_type"] == "PLANNING_RETURNED" for row in events) == 1
    with pytest.raises(HTTPException):
        owner_return.confirm(held, "同一版不得退回两次", held.confirmation)
    chat.state = chat.call("status", {"project_id": chat.pid, "identity": chat.people["lead"]})
    proposal = chat.propose()
    assert chat.packet["context"]["return_reason"] == "只需要核对本地草案，不对外发布"
    assert chat.answer(proposal)["stage"] == "REVIEW_PLAN"
    assert not chat.lab.db.list("tasks")
    assert chat.answer(chat.review())["orders"]


@pytest.mark.parametrize("case,status", [
    ("wrong_owner", 403), ("wrong_confirmation", 422), ("missing_confirmation", 422),
    ("empty_reason", 422), ("stale_version", 409), ("wrong_project", 404),
    ("wrong_database", 409), ("active", 409), ("pending", 409), ("expired", 403),
    ("wrong_root", 403), ("disabled", 403),
])
def test_owner_return_refuses_without_changing_held_plan(chat, held, monkeypatch, tmp_path, case, status):
    confirmation = held.confirmation
    reason = "只保留本地草案"
    if case == "wrong_owner":
        monkeypatch.setattr(owner_return, "windows_interactive_file_owner", lambda path: False)
        with pytest.raises(HTTPException) as refused:
            owner_return.inspect(chat.pid)
        assert refused.value.status_code == 403
    elif case == "wrong_confirmation":
        confirmation += "!"
    elif case == "missing_confirmation":
        confirmation = None
    elif case == "empty_reason":
        reason = " "
    elif case == "stale_version":
        other = "0" * 64 if held.version != "0" * 64 else "1" * 64
        held = replace(held, version=other)
        confirmation = held.confirmation
    elif case == "wrong_project":
        other = chat.lab.post("/api/v1/projects", {"title": "other", "goal": "test goal"})["project_id"]
        held = replace(held, project_id=other)
    elif case == "wrong_database":
        held = replace(held, database=tmp_path / "different.db")
    elif case == "active":
        chat.lab.db.update("planning_cases", chat.pid, {"stage": "ACTIVE"})
    elif case == "pending":
        chat.lab.db.update("planning_cases", chat.pid, {"pending": True})
    elif case == "expired":
        spec = chat.lab.db.get("planning_cases", chat.pid)["spec"]
        spec["expires_at"] = (now() - timedelta(seconds=1)).isoformat()
        chat.lab.db.update("planning_cases", chat.pid, {"spec": spec})
    elif case == "wrong_root":
        monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "not-the-configured-root")
    elif case == "disabled":
        monkeypatch.setenv("CEO_AGENT_LOCAL_DRAFTS", "0")
    state = chat.lab.db.get("planning_cases", chat.pid)
    events = chat.lab.db.events(chat.pid)
    with pytest.raises(HTTPException) as denied:
        owner_return.confirm(held, reason, confirmation)
    assert denied.value.status_code == status
    assert chat.lab.db.get("planning_cases", chat.pid) == state
    assert chat.lab.db.events(chat.pid) == events
    assert not chat.lab.db.list("tasks")


def test_no_configured_database_is_never_created(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.chdir(tmp_path)
    for setting in (None, "other.db", str(tmp_path / "absent.db")):
        if setting:
            monkeypatch.setenv("CEO_AGENT_DB", setting)
        else:
            monkeypatch.delenv("CEO_AGENT_DB", raising=False)
        with pytest.raises(ValueError):
            owner_return.configured_database()
    assert list(tmp_path.iterdir()) == []


def test_existing_owner_control_not_exposed_on_default_web_or_coordinator(chat, held):
    before = chat.lab.db.get("planning_cases", held.project_id)
    request = {"project_id": held.project_id, "version": held.version}
    assert chat.lab.client.post("/dashboard/api/planning-return", json=request).status_code == 404
    chat.call("return", request, 404)
    assert chat.lab.db.get("planning_cases", held.project_id) == before


def test_native_owner_can_use_only_active_receipt_without_inheriting_codex_env(chat, held, monkeypatch):
    path = held.database
    stat = path.stat()
    receipt = owner_runtime.Instance("0" * 32, 50, 100, str(path), stat.st_dev, stat.st_ino, "1", "1", None)
    for key in ("CEO_AGENT_DB", "CEO_AGENT_PLANNING", "CEO_AGENT_LOCAL_DRAFTS", "CEO_AGENT_DOT_ROOT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(owner_runtime, "active", lambda: [receipt])
    monkeypatch.setattr(owner_runtime, "load", lambda key: receipt)
    shown = owner_return.inspect(chat.pid)
    assert shown.instance == receipt
    assert owner_return.confirm(shown, "仅本地修改", shown.confirmation) == {"stage": "PROPOSE"}
    assert "CEO_AGENT_PLANNING" not in owner_return.os.environ


@pytest.mark.parametrize("case", ["stale", "ambiguous", "wrong_project"])
def test_native_owner_refuses_unverified_or_other_instance(chat, held, monkeypatch, case):
    path = held.database
    stat = path.stat()
    receipt = owner_runtime.Instance("0" * 32, 50, 100, str(path), stat.st_dev, stat.st_ino, "1", "1", None)
    before = chat.lab.db.get("planning_cases", chat.pid)
    monkeypatch.setattr(owner_runtime, "active", lambda: [receipt])
    if case == "stale":
        shown = owner_return.inspect(chat.pid)
        monkeypatch.setattr(owner_runtime, "load", lambda key: (_ for _ in ()).throw(ValueError("expired")))
        with pytest.raises(HTTPException) as refused:
            owner_return.confirm(shown, "仅本地修改", shown.confirmation)
    else:
        pid = chat.pid
        if case == "ambiguous":
            monkeypatch.setattr(owner_runtime, "active", lambda: [receipt, replace(receipt, instance="f" * 32)])
        else:
            pid = chat.lab.post("/api/v1/projects", {"title": "another", "goal": "a new goal"})["project_id"]
            # The active instance is real but does not own this project's selected proposal.
        with pytest.raises(HTTPException) as refused:
            owner_return.inspect(pid)
    assert refused.value.status_code in (404, 409)
    assert chat.lab.db.get("planning_cases", chat.pid) == before
