"""Isolated replay of the local 4.1 workflow through the product routes."""
from copy import deepcopy
import json

import pytest
from fastapi import HTTPException

from services.control_plane.planning import continuation
from tests.addendum.test_direct_drafts import chat


def intake(chat):
    message = chat.lab.db.get("coordinator_messages", chat.start["message_id"])
    fields = {"session_id": chat.start["session_id"], "thread_id": message["thread_id"],
              "content": message["content"], "dedupe_key": "registered-" + message["thread_id"]}
    return chat.call("intake", fields)


def design(chat, monkeypatch, *, gate=False):
    monkeypatch.setenv("CEO_AGENT_WORKFLOW_41", "1")
    reserved = intake(chat)
    assert reserved["stage"] == "PREVIEW"
    assert intake(chat)["project_id"] == reserved["project_id"]
    chat.start["message_id"] = reserved["message_id"]
    pid = reserved["project_id"]
    assert not chat.lab.db.list("tasks", "project_id", pid)
    assert chat.lab.db.get("projects", pid)["status"] == "DRAFT"
    chat.lab.post(f"/api/v1/projects/{pid}/plan", {}, 409)
    chat.triage()
    assert chat.pid == pid
    chat.answer(chat.p.triage())
    if gate:
        state = chat.lab.db.get("planning_cases", pid)
        state = chat.lab.db.update("planning_cases", pid, {"blockers": [
            {"id": "android-test", "issue": "TEST", "detail": "Physical Android candidate validation"}
        ]})
        assert chat.call("status", {"project_id": pid, "identity": chat.people["lead"]})["stage"] == "NEEDS_OWNER"
        result = continuation.design_gate_defer(chat.lab.db, pid, "android-test", state["version"], "After candidate", "ANDROID_PHYSICAL")
        assert result["status"] == "DEFERRED_NOT_PASSED"
        chat.state = chat.call("status", {"project_id": pid, "identity": chat.people["lead"]})
    proposal = chat.propose()
    proposal["tasks"][0]["acceptance"].append("In the Markdown quote 'upload', not an actual operation.")
    chat.answer(proposal)
    packet = chat.review()
    assert chat.packet["context"]["original"]["wording_review"] == ["draft0"]
    chat.answer(packet)
    return pid


def complete_design(chat):
    for order in chat.state["orders"]:
        work = chat.lab.claim(order["task_id"], chat.p.people["worker"])
        assert work["charter"]["rules"]["tools"] == ["text"]
        assert work["charter"]["rules"]["network"] == "deny"
        chat.lab.submit(work, name="would-run.exe", status=422)
        attempt = chat.lab.submit(work)
        assert chat.lab.review(attempt)["conclusion"] == "PASSED"


def test_prepared_issue_does_not_grant_even_without_keyword_veto(chat, monkeypatch):
    pid = design(chat, monkeypatch)
    task = chat.state["orders"][0]["task_id"]
    request = {"project_id": pid, "identity": chat.people["worker"], "task_id": task,
               "source_ref": "native-msg-1", "kind": "CHANGE_REQUEST", "summary": "Review proposed scope"}
    history = {"project_id": pid, "identity": chat.people["lead"]}
    chat.call("channel-note", {**request, "identity": chat.people["ops"]}, 403)
    assert chat.call("channel-note", request) == chat.call("channel-note", request)
    assert chat.call("channel-note", request)["delivery"] == "PROJECT_RECORD_ONLY"
    chat.call("channel-note", {**request, "summary": "Different scope"}, 409)
    assert chat.call("channel", history)["notes"][0]["kind"] == "CHANGE_REQUEST"
    assert chat.lab.db.get("tasks", task)["status"] == "READY"
    complete_design(chat)
    assert chat.lab.db.get("projects", pid)["status"] == "COMPLETED"


def plan():
    node = {"key": "candidate", "profile": "workflow_worker", "title": "Build candidate",
            "mission": "Prepare bounded offline candidate", "reason": "Implementation phase",
            "permissions": ["text"], "acceptance": ["candidate evidence"],
            "budget": {"requests": 3, "tokens": 1000}}
    charter = {"tools": ["text"], "network": "deny", "harness": "codex"}
    return {"nodes": [node], "tasks": [{"key": "candidate", "node": "candidate", "title": "Candidate",
              "description": "Prepare candidate evidence", "charter": charter},
             {"key": "acceptance", "node": "candidate", "title": "Physical acceptance",
              "description": "Outcome of physical verification", "dependencies": ["candidate"], "charter": charter}]}


def test_same_id_candidate_gate_no_early_test_or_unauthorized_write(chat, monkeypatch):
    pid = design(chat, monkeypatch, gate=True)
    complete_design(chat)
    version = chat.lab.db.get("planning_cases", pid)["version"]
    gate = {"android-test": {"candidate": "candidate", "acceptance": "acceptance"}}
    workers = {"candidate": chat.p.ids["worker"], "acceptance": chat.p.ids["worker"]}
    bad = deepcopy(plan())
    bad["tasks"][0]["charter"]["write"] = ["src"]
    with pytest.raises(HTTPException, match="verified host"):
        continuation.request(chat.lab.db, pid, version, bad, workers, gate)
    ticket = continuation.request(chat.lab.db, pid, version, plan(), workers, gate)
    assert ticket["status"] == "AWAITING_OWNER"
    assert len(chat.lab.db.list("tasks", "project_id", pid)) == 2
    with pytest.raises(HTTPException, match="stale"):
        continuation.approve(chat.lab.db, pid, "incorrect")
    active = continuation.approve(chat.lab.db, pid, ticket["digest"])
    assert continuation.approve(chat.lab.db, pid, ticket["digest"]) == active
    assert active["project_id"] == pid and len(chat.lab.db.list("tasks", "project_id", pid)) == 4
    task = active["task_ids"]["candidate"]
    chat.lab.claim(task, chat.p.people["ops"], status=403)
    order = chat.lab.claim(task, chat.p.people["worker"])
    revision = "a" * 40
    config = "b" * 64
    result = chat.lab.post("/results", {**chat.lab.lease(order), "attempt_id": order["attempt_id"],
        "idempotency_key": "candidate", "status": "SUBMITTED", "summary": "candidate manifest",
        "artifacts": [{"name": "candidate.txt", "content": "Synthetic build; no physical run"}],
        "evidence": [{"artifact_index": 0, "statement": json.dumps({"candidate_revision": revision,
                                                                  "config_sha256": config})}],
        "trace_id": "candidate"}, 201)
    aid = result["attempt_id"]
    ref = result["evidence_ids"][0]
    artifact = chat.lab.db.get("artifacts", result["artifact_ids"][0])
    acceptance_task = active["task_ids"]["acceptance"]
    chat.lab.claim(acceptance_task, chat.p.people["worker"], status=409)
    assert chat.lab.review(result)["conclusion"] == "PASSED"
    acceptance = chat.lab.submit(chat.lab.claim(acceptance_task, chat.p.people["worker"]))
    acceptance_aid = acceptance["attempt_id"]
    reviewer = chat.lab.cap("gate-reviewer")["declaration"]["identity"]
    args = {"identity": reviewer, "idempotency_key": "review", "conclusion": "PASSED",
            "trace_id": "review", "evidence_refs": acceptance["evidence_ids"]}
    chat.lab.post(f"/attempts/{acceptance_aid}/review", args, 409)
    with pytest.raises(HTTPException, match="not evidence"):
        continuation.confirm_test(chat.lab.db, pid, "android-test", aid, ref, "not-this-build",
                                  "ANDROID_PHYSICAL", "synthetic-test-receipt", revision, config, "phone-1")
    with pytest.raises(HTTPException, match="method"):
        continuation.confirm_test(chat.lab.db, pid, "android-test", aid, ref, artifact["sha256"],
                                  "SIMULATOR", "synthetic-simulator", revision, config, "phone-1")
    with pytest.raises(HTTPException, match="manifest"):
        continuation.confirm_test(chat.lab.db, pid, "android-test", aid, ref, artifact["sha256"],
                                  "ANDROID_PHYSICAL", "synthetic-run", revision, "c" * 64, "phone-1")
    continuation.confirm_test(chat.lab.db, pid, "android-test", aid, ref, artifact["sha256"],
                              "ANDROID_PHYSICAL", "synthetic-test-receipt", revision, config, "phone-1")
    assert chat.lab.post(f"/attempts/{acceptance_aid}/review", args, 201)["conclusion"] == "PASSED"
    assert chat.lab.db.get("projects", pid)["status"] == "COMPLETED"


def test_owner_mutations_are_not_http_or_piped_cli(chat, monkeypatch):
    from services.control_plane import organization
    monkeypatch.setenv("CEO_AGENT_WORKFLOW_41", "1")
    chat.call("workflow-approve-implementation", {}, 404)
    chat.call("workflow-defer-test", {}, 404)
    chat.call("workflow-confirm-candidate-test", {}, 404)
    class NotInteractive:
        def isatty(self):
            return False
    monkeypatch.setattr(organization.sys, "stdin", NotInteractive())
    for action in organization.WORKFLOW_OWNER_COMMANDS:
        with pytest.raises(HTTPException, match="interactive Windows"):
            organization.run(action, {})


def test_explicit_number_only_can_be_reserved_without_launch_intent(chat, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_WORKFLOW_41", "1")
    old = chat.lab.db.get("coordinator_messages", chat.start["message_id"])
    request = {"session_id": chat.start["session_id"], "thread_id": old["thread_id"],
               "dedupe_key": "register-explicitly", "content": "Do not start; design only?"}
    result = chat.call("register", request)
    pid = result["project_id"]
    assert result["stage"] == "REGISTERED" and not result["orders"]
    assert chat.call("register", request) == result
    chat.call("register", {**request, "content": "different"}, 409)
    state = chat.call("start", {**chat.start, "message_id": result["message_id"]})
    assert state["stage"] == "NEEDS_OWNER" and state["project_id"] == pid
    assert not chat.lab.db.list("tasks", "project_id", pid)
    monkeypatch.delenv("CEO_AGENT_WORKFLOW_41")
    chat.call("register", request, 403)
    chat.lab.post(f"/api/v1/projects/{pid}/plan", {}, 409)


def test_attested_phase_uses_frozen_workspace_scope(chat, monkeypatch):
    from datetime import timedelta
    from packages.contracts.schemas import now
    from services.control_plane import governance
    pid = design(chat, monkeypatch)
    complete_design(chat)
    version = chat.lab.db.get("planning_cases", pid)["version"]
    payload = plan()
    payload["nodes"][0]["permissions"] = ["text", "files"]
    payload["tasks"] = payload["tasks"][:1]
    require = ["native_files", "native_tools", "native_network"]
    payload["tasks"][0]["charter"].update(tools=["text", "files"], require=require,
                                             write=["src"], read=["src"])
    worker = chat.p.ids["worker"]
    with pytest.raises(HTTPException, match="verified host"):
        continuation.request(chat.lab.db, pid, version, payload, {"candidate": worker})
    governance.attest(chat.lab.db, worker, {key: "b" * 64 for key in require},
                      now() + timedelta(minutes=10), "synthetic-lab-proof")
    ticket = continuation.request(chat.lab.db, pid, version, payload, {"candidate": worker})
    active = continuation.approve(chat.lab.db, pid, ticket["digest"])
    order = chat.lab.claim(active["task_ids"]["candidate"], chat.p.people["worker"])
    assert set(order["charter"]["rules"]["tools"]) == {"text", "files"}
    assert order["charter"]["rules"]["network"] == "deny"
    assert chat.lab.command(order, "workspace", operation="write", path="src/test.txt", content="test")["path"] == "src/test.txt"
    chat.lab.command(order, "workspace", status=403, operation="write", path="outside/no.txt", content="test")
    governance.attest(chat.lab.db, worker, {key: "c" * 64 for key in require},
                      now() + timedelta(minutes=10), "superseding-proof")
    chat.lab.command(order, "workspace", status=403, operation="read", path="src/test.txt")
