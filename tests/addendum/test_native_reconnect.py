"""The returned manager can be reassigned only by a fresh local operator decision."""
from copy import copy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from services.control_plane import local_workbench, native_team, planning, windows_consent, workbench_owner
from services.control_plane.codex_session import isolation_report, thread_request, Reply
from services.control_plane.native_planning import command
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_desktop_controls import observed
from tests.addendum.test_native_execution import state, submit, take
from tests.addendum.test_native_renewal import bound, checkpoint, complete, plan, renew
from tests.addendum.test_reviewed_dispatch import verified


def controls(team):
    team.client.controls = {sid: isolation_report(dict(observed(sid), model=model),
                            thread_request("empty", model), team.desktop.sha)
                            for sid, model in team.client.threads.items() if len(sid) == 36}


@pytest.fixture
def returned(checkpoint, monkeypatch, lab):
    db, _, old = checkpoint
    renew(db, old)
    complete(old, plan(old.actors, unlimited=True))

    def review(sid, packet):
        proposal = packet["context"]["proposal"]
        reply = dict(proposal=proposal, verdict="ACCEPT", originals_verified=True, boundary_verified=True,
                     budget_verified=True, evidence=["brief"], reason="ok")
        return Reply("review", reply, ImportedUsage(ref="codex:review", status="OBSERVED", input_tokens=5000,
                     output_tokens=5, source_ref=f"codex:{sid}:review"))

    old.client.turn = review
    assert command(old, {"op": "next"})["stage"] == "AWAITING_APPROVAL"
    controls(old)
    view = workbench_owner.preview(db, old.pid, old.build, old.instance, native=old)
    assert not view["blocked"]
    verified(monkeypatch, lambda *args: None)
    workbench_owner.decide(db, old.pid, old.build, old.instance,
                           workbench_owner.Action(action="approve", digest=view["digest"]), native=old)
    p = SimpleNamespace(db=db, pid=old.pid, team=old, called=[], ids={"pm": old.actors[1], "review": old.actors[3]})
    assert take(p, "pm", {"action": "claim", "start": True})["phase"] == "RUNNING"
    assert take(p, "pm", submit("first"))["phase"] == "SUBMITTED"
    assert take(p, "review", dict(action="review", conclusion="CHANGES_REQUESTED", reason="trace"))["phase"] == "RETURNED"

    first = next(iter(state(p)["bindings"]))
    answer = command(old, {"op": "message", "answer": dict(action="ask", task_id=first, key="old",
                     text="old manager question", target=p.ids["pm"])})
    assert take(p, "pm", {"action": "answer", "text": "old manager reply"})["status"] == "APPLIED"
    command(old, {"op": "message", "answer": dict(action="close", task_id=first, message_id=answer["id"])})
    team = copy(old)
    team.build = "b" * 40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", team.build)
    team.launch_ref = "other-live-channel"
    team.actors = [old.actors[0]]
    team.client = SimpleNamespace(confirmed=lambda: True, live=lambda: True, threads={}, preflight_turn=lambda _: None)
    for name in ("next-manager", "next-worker", "next-review"):
        sid = str(uuid4())
        person = lab.cap(name, identity=dict(harness="codex", agent_id=name, provider_session_id=sid))
        team.actors.append(person["capability_id"])
        team.client.threads[sid] = person["declaration"]["model"]
    controls(team)
    p.old = old
    p.team = team
    return p


def reconnect(p, view):
    request = native_team.Command(action="resume_orders", digest=view["digest"])
    return p.team.act(p.db, request, None)


def _connect_during_checkpoint(db, team, protocol, ready, monkeypatch):
    before = db.get("planning_cases", team.pid)
    original, connected = protocol.checkpoint, team.client
    team.client, team.status = None, "CONNECTING"

    def finish_connection(*args):
        result = original(*args)
        team.client, team.status = connected, "DISCONNECTED"
        return result

    with monkeypatch.context() as patch:
        patch.setattr(protocol, "checkpoint", finish_connection)
        view = team.view(db)
    assert view["status"] == "BUSY" and not view["can_connect"] and "digest" not in view
    assert view["launch_ref"] == team.launch_ref
    offer = team.view(db)
    assert offer["status"] == ready and not offer["can_connect"]
    assert db.get("planning_cases", team.pid) == before


def test_orders_connect_during_checkpoint_preserves_originals(returned, monkeypatch):
    _connect_during_checkpoint(returned.db, returned.team, native_team.native_reconnect, "ORDERS_READY", monkeypatch)


def test_planning_connect_during_checkpoint_requires_renewal(checkpoint, monkeypatch):
    db, _, team = checkpoint
    _connect_during_checkpoint(db, team, native_team.native_renewal, "RESUME_READY", monkeypatch)


def test_reconnect_from_return_does_not_create_tasks_or_inherit_a_claim(returned, monkeypatch):
    p = returned
    before = state(p)
    team = p.team
    view = team.view(p.db)
    assert view["status"] == "ORDERS_READY"
    calls = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: calls.append(args[-1]))
    with pytest.raises(HTTPException):
        command(team, {"op": "next"})
    receipt = reconnect(p, view)
    assert reconnect(p, view) == receipt and len(calls) == 1 and "重新领单" in calls[0]
    assert team.view(p.db)["status"] == "CONNECTED"
    after = state(p)
    for key in ("authorization", "input", "spec", "calls", "decision", "budget", "proposal", "activation"):
        assert before[key] == after[key]
    for key in ("receipt", "execution", "started", "succession", "scope"):
        assert before["engineering"].get(key) == after["engineering"].get(key)
    assert list(before["bindings"]) == list(after["bindings"])
    assert len(p.db.list("tasks")) == 2 and len(p.db.list("attempts")) == 1
    board = command(team, {"op": "board"})
    assert not board["messages"] and board["archived_messages"][-1]["answer"] == "old manager reply"
    from services.control_plane import workbench_roles
    assert not workbench_roles.board(p.db, p.pid, team.actors[1])["archived_messages"]
    assert [t["receiver"] for t in board["orders"]] == team.actors[1:3]
    assert [t["phase"] for t in board["orders"]] == ["RETURNED", "DEPENDENCY"]
    with pytest.raises(HTTPException):
        command(p.old, {"op": "next"})
    p.ids.update(pm=team.actors[1], worker=team.actors[2], review=team.actors[3])
    assert take(p, "pm", {"action": "claim","start": True})["phase"] == "RUNNING"
    assert take(p, "pm", submit("second"))["phase"] == "SUBMITTED"
    passed = dict(action="review", conclusion="PASSED", reason="read original")
    assert take(p, "review", passed)["phase"] == "DONE"
    assert p.called[-1]["record"]["native_receipt"]["round"] == 2
    assert take(p, "worker", {"action": "claim","start": True})["phase"] == "RUNNING"
    assert take(p, "worker", {"action": "files", "write": [{"path": "site/check.md","content": "done"}]})["phase"] == "RUNNING"
    assert take(p, "worker", submit("worker"))["phase"] == "SUBMITTED"
    assert take(p, "review", passed)["phase"] == "DONE"
    assert command(team, {"op": "board"})["project_status"] == "COMPLETED"


@pytest.mark.parametrize("drift", ["root", "source", "control", "actor", "approval", "conflict", "copy",
                                    "in_flight", "pending", "claim", "task", "hold", "receipt", "scope"])
def test_cannot_reassign_through_stale_or_invalid_return(returned, monkeypatch, drift):
    p = returned
    view = p.team.view(p.db)
    assert view["status"] == "ORDERS_READY"
    st = state(p)
    w = st["engineering"]
    first, last = st["bindings"]
    if drift == "root":
        p.team.root = "foreign"
    elif drift == "source":
        p.team.baseline = "D:/different"
    elif drift == "control":
        p.team.client.controls.clear()
    elif drift == "actor":
        p.team.actors[1] = p.old.actors[1]
    elif drift == "approval":
        w["receipt"]["digest"] = "f"*64
    elif drift == "conflict":
        w["execution"][0]["conflict"] = True
    elif drift == "copy":
        w["snapshot"] = {}
    elif drift == "in_flight":
        w["execution"][-1]["status"] = "RESERVED"
    elif drift == "pending":
        w["messages"] = {"test": {"status": "DELIVERED"}}
    elif drift == "claim":
        p.db.update("tasks", last, {"attempt_ids": ["new"]})
    elif drift == "task":
        p.db.update("tasks", first, {"description": "other"})
    elif drift == "hold":
        st["holds"][last] = "held"
    elif drift == "receipt":
        w["execution"][0]["usage"]["source_ref"] = "codex:another:1"
    else:
        w["scope"] = "new scope"
    p.db.put("planning_cases", st, expected_version=st["version"])
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: pytest.fail("must reject before asking"))
    assert p.team.view(p.db)["status"] == "BLOCKED"
    with pytest.raises(HTTPException):
        reconnect(p, view)
    assert not state(p)["engineering"].get("execution_link")


@pytest.mark.parametrize("followup", ["rejected_claim", "closed_question"])
def test_after_return_usage_stays_in_ledger_but_not_in_the_prior_submission(returned, monkeypatch, followup):
    p = returned
    fresh, p.team = p.team, p.old
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.old.build)
    attempt = p.db.list("attempts")[0]
    if followup == "rejected_claim":
        result = take(p, "pm", {"action": "claim", "unexpected": "field"})
        assert result["status"] == "REJECTED"
    else:
        result = take(p, "pm", {"action": "ask", "target": "根协调者", "text": "What changed?"})
        ref = dict(task_id=attempt["task_id"], message_id=result["result"]["question"])
        command(p.old, {"op": "message", "answer": dict(action="ack", **ref)})
        command(p.old, {"op": "message", "answer": dict(action="answer", text="See review.", **ref)})
        assert take(p, "pm", {"action": "close"})["status"] == "APPLIED"
    assert result["phase"] == "RETURNED"
    ledger = state(p)["engineering"]["execution"]
    followup_turn = next(t for t in ledger if t["key"] == result["key"])
    assert followup_turn["attempt"] == attempt["attempt_id"] and followup_turn["charged"] > 0
    # A later, successful submission includes its own earlier refusal, but no
    # subsequent re-claim events may be counted again in the prior submission.
    assert take(p, "pm", {"action": "claim", "start": True})["phase"] == "RUNNING"
    assert take(p, "pm", {"action": "submit"})["status"] == "REJECTED"
    assert take(p, "pm", submit("updated"))["phase"] == "SUBMITTED"
    assert take(p, "review", dict(action="review", conclusion="CHANGES_REQUESTED", reason="revise"))["phase"] == "RETURNED"
    p.team = fresh
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", fresh.build)
    view = fresh.view(p.db)
    assert view["status"] == "ORDERS_READY"
    assert view["turns"] == len(ledger) + 4
    reconnect(p, view)
    assert state(p)["engineering"]["execution"][:len(ledger)] == ledger
    assert p.db.get("attempts", attempt["attempt_id"])["usage"] == attempt["usage"]


def test_legacy_measured_return_without_channel_hashes_checks_original_records(returned, monkeypatch):
    from services.control_plane import native_reconnect
    p = returned
    original_events = p.db.events

    def past_events(*args, **kwargs):
        page = original_events(*args, **kwargs)
        for e in page["items"]:
            if e["event_type"] == "WORKBENCH_UPDATED" and e["payload"].get("operation") == "execution":
                e["payload"].pop("receipt")
        return page

    monkeypatch.setattr(p.db, "events", past_events)
    s = state(p)
    turns = s["engineering"]["execution"]
    for t in turns:
        t.pop("channel")
    native_reconnect.checkpoint(p.db, p.team, s)
    turns[1]["reply"] = "changed"
    with pytest.raises(HTTPException, match="historical reply"):
        native_reconnect.checkpoint(p.db, p.team, s)
    turns[1]["reply"] = state(p)["engineering"]["execution"][1]["reply"]
    turns[0]["usage"].update(status="UNAVAILABLE", input_tokens=None, output_tokens=None, source_ref=None)
    turns[0]["charged"] = turns[0]["reserved"]
    with pytest.raises(HTTPException, match="unmeasured historical"):
        native_reconnect.checkpoint(p.db, p.team, s)


def test_reconnected_reviewer_must_read_last_page_and_approve_that_receipt(returned):
    p = returned
    reconnect(p, p.team.view(p.db))
    p.ids.update(pm=p.team.actors[1], worker=p.team.actors[2], review=p.team.actors[3])
    assert take(p, "pm", {"action": "claim", "start": True})["phase"] == "RUNNING"
    assert take(p, "pm", submit("revised"))["phase"] == "SUBMITTED"
    passed = dict(action="review", conclusion="PASSED", reason="checked")
    assert take(p, "review", passed)["phase"] == "DONE"
    assert take(p, "worker", {"action": "claim", "start": True})["phase"] == "RUNNING"
    change = {"path": "site/large.txt", "content": "a" * 8000 + "last page"}
    assert take(p, "worker", {"action": "files", "write": [change]})["status"] == "APPLIED"
    assert take(p, "worker", submit("test"))["phase"] == "SUBMITTED"
    assert take(p, "review", passed)["status"] == "REJECTED"
    assert take(p, "review", {"action": "more"})["status"] == "APPLIED"
    first = p.called[-1]["record"]
    result = take(p, "review", passed)
    last = p.called[-1]["record"]
    assert first["more"] and first["page"] == 1 and last["page"] == 2 and not last["more"]
    assert last["excerpts"] == {"site/large.txt": "last page"}
    assert first["native_receipt"]["id"] != last["native_receipt"]["id"] == result["result"]["receipt_id"]
    assert result["phase"] == "DONE" and command(p.team, {"op": "board"})["project_status"] == "COMPLETED"


def test_disconnected_owner_cannot_address_departed_roles(returned, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app
    p = returned
    dist = tmp_path / "release"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, p.team.build, p.team.instance, native=p.team)
    origin = "http://127.0.0.1:7100"
    project = "/api/v1/workbench/projects/" + p.pid
    client = TestClient(app, base_url=origin)
    headers = {"Origin": origin, "X-Workbench-Window": str(uuid4())}
    assert client.post(project + "/unlock", headers=headers).status_code == 200
    st = state(p)
    for body in [dict(action="ask", key="n1", target=p.old.actors[1], text="question"),
                 dict(action="request_claim", key="n2", task_id=next(iter(st["bindings"])))]:
        assert client.post(project + "/messages", headers=headers, json=body).status_code == 403
    assert state(p) == st and p.team.view(p.db)["status"] == "ORDERS_READY"


@pytest.mark.parametrize("damage", ["empty", "remove_review", "change_review", "reply", "bad_link", "missing_order"])
def test_reconnect_needs_original_attempts_and_all_usage(returned, damage):
    p = returned
    st = state(p)
    ee = st["engineering"]["execution"]
    if damage == "empty":
        ee.clear()
    elif damage == "remove_review":
        ee.pop(2)
    elif damage == "change_review":
        ee[2]["result"]["review"] = "foreign"
    elif damage == "reply":
        ee[0]["reply"] = "x" * 64
    elif damage == "bad_link":
        ee[1]["task"] = "another"
    else:
        p.db.update("host_work_orders", ee[0]["attempt"], {"claim_key": "different"})
    p.db.put("planning_cases", st, expected_version=st["version"])
    assert p.team.view(p.db)["status"] == "BLOCKED"


def test_unmeasured_real_turns_use_transport_binding_and_keep_usage_unavailable(returned):
    from services.control_plane.codex_session import Reply
    from services.control_plane.native_planning import command
    from services.control_plane.planning.contracts import ImportedUsage
    p = returned
    reconnect(p, p.team.view(p.db))
    p.ids["judge"] = p.team.actors[3]
    for i, action in enumerate([{"action": "claim"}, {"action": "start"}, submit("original")]):
        def respond(sid, packet):
            ref = "m-" + str(i)
            return Reply(ref, action, ImportedUsage(ref="codex:"+ref))
        p.team.client.turn = respond
        result = command(p.team, {"op": "next"})
        assert result["status"] == "APPLIED" and result["usage"]["status"] == "UNAVAILABLE"
    assert take(p, "judge", {"action": "review","conclusion": "PASSED","reason": "ok"})["phase"] == "DONE"
    receipt = p.called[-1]["record"]["native_receipt"]
    assert all(t["usage"] == "UNAVAILABLE" for t in receipt["turns"])
    assert p.db.list("attempts")[-1]["usage"]["status"] == "UNAVAILABLE"


def test_cannot_start_revision_on_an_obsolete_plan_roster(returned):
    from services.control_plane.planning import feedback
    p = returned
    reconnect(p, p.team.view(p.db))
    tid = list(state(p)["bindings"])[1]
    feedback.record(p.db, p.pid, dict(id="note", task_id=tid, trigger="NEW_EVIDENCE", condition="terms",
                    effect="scope", outcome="UNMEASURED", evidence=["brief"]))
    with pytest.raises(HTTPException, match="reconnected"):
        feedback.reopen(p.db, p.pid, "note", [p.old.actors[2]])
    assert state(p)["stage"] == "ACTIVE" and not state(p)["holds"]


def test_change_during_confirmation_cannot_reconnect(returned, monkeypatch):
    p = returned
    view = p.team.view(p.db)
    assert view["status"] == "ORDERS_READY"
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: p.team.client.controls.clear())
    with pytest.raises(HTTPException):
        reconnect(p, view)
    assert not state(p)["engineering"].get("execution_link")


def test_review_return_compares_instants_even_at_equal_windows_clock_tick(returned):
    from datetime import datetime, timedelta
    from services.control_plane import native_receipt

    p = returned
    case = state(p)
    first = next(iter(case["bindings"]))
    manager = p.db.get("tasks", first)
    timeline = native_receipt.history(p.db, case, checkpoint=True)
    event = timeline[manager["attempt_ids"][-1]][-1][1]
    judge = next(e for e in case["engineering"]["execution"] if e.get("action") == "review")
    settled = datetime.fromisoformat(judge["settled_at"])
    # Store.event emits Z, while ledger timestamps use +00:00.
    event["created_at"] = settled.isoformat().replace("+00:00", "Z")
    native_receipt.returned(p.db, case, manager, timeline)
    event["created_at"] = (settled + timedelta(microseconds=1)).isoformat().replace("+00:00", "Z")
    with pytest.raises(HTTPException, match="inconsistent independent return"):
        native_receipt.returned(p.db, case, manager, timeline)
