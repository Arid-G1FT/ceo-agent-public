"""A single answered manager question lost its close at the first acceptance gate."""
import json
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256

import pytest
from fastapi import HTTPException

from packages.contracts import schemas
from services.control_plane import local_workbench, native_checkpoint, native_receipt, native_reconnect, workbench_roles
from services.control_plane.native_planning import command
from tests.addendum.test_development_recovery import write
from tests.addendum.test_long_review_recovery import (
    CLAIM, accept, ask, board, bound, checkpoint, delegated, developing, finished, interrupted, judge, pilot, ready,
    reject_stored_case, returned, second_incident, state, submit, take,
)


def resume_gate(p, monkeypatch):
    first, tid, ids = second_incident(p, monkeypatch, True)
    second = accept(p)
    assert take(p, "seat-12", {"action": "more"}, ticket=tid)["status"] == "APPLIED"
    assert judge(p, tid) == "DONE"
    gate, seat = ids[5], "seat-0"
    assert take(p, seat, CLAIM, ticket=gate)["phase"] == "RUNNING"
    job = p.db.get("tasks", gate)["attempt_ids"][0]
    sent = take(p, seat, dict(action="ask", target="根协调者", text="Please send the original split"), ticket=gate)
    mid = sent["result"]["question"]
    for action in ("ack", "answer"):
        body = dict(action=action, message_id=mid, task_id=gate)
        if action == "answer":
            body["text"] = "Original split and deliveries"
        command(p.team, dict(op="message", answer=body))

    def lost(packet):
        assert packet["message_id"] == mid and packet["answer"] == body["text"]
        raise HTTPException(503, "lost close")

    with pytest.raises(HTTPException, match="lost close"):
        take(p, seat, {"action": "close"}, during=lost, ticket=gate)
    before = state(p)
    ledger = before["engineering"]["execution"]
    assert ledger[-1]["status"] == "RESERVED" and ledger[-1]["task"] is None
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref, p.team.build = "after-close", "5" * 40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    deadline = datetime.fromisoformat(p.db.get("attempts", job)["lease_expires_at"])
    monkeypatch.setattr(schemas, "now", lambda: deadline - timedelta(seconds=1))
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, before)
    monkeypatch.setattr(schemas, "now", lambda: deadline + timedelta(seconds=1))
    offer, _ = native_reconnect.offer(p.db, p.team, before)
    assert offer["orders_done"] == 9 and offer["expired"] == {job: gate}
    assert offer["interrupted_close"] == ledger[-1] and offer["answered_message"] == mid
    assert len(offer["isolated_reviews"]) == 2 and "Original split" not in str(offer)
    for key in ("actor", "prompt", "reserved", "attempt", "node"):
        changed = deepcopy(before)
        changed["engineering"]["execution"][-1][key] = "wrong"
        reject_stored_case(p, changed)
    for key in ("answer", "target", "task_id", "status", "sender"):
        changed = deepcopy(before)
        changed["engineering"]["messages"][mid][key] = "wrong"
        reject_stored_case(p, changed)
    assert state(p) == before and len(p.prompts) == 2
    link = accept(p)
    assert link["previous"] == second["digest"] and len(p.prompts) == 3
    assert "未闭环" in p.prompts[-1][-1] and ledger[-1]["key"] in p.prompts[-1][-1]
    assert native_reconnect.accept(p.db, p.team, link["digest"], None) == link and len(p.prompts) == 3
    after = state(p)
    work = after["engineering"]
    assert work["execution"][:-1] == ledger[:-1]
    assert work["execution"][-1] == dict(ledger[-1], status="OUTCOME_UNKNOWN", charged=ledger[-1]["reserved"])
    assert work["development_history"] == before["engineering"]["development_history"]
    assert all(after["bindings"][k] == before["bindings"][k] for k in link["frozen"])
    assert p.db.get("attempts", job)["status"] == "CANCELLED"
    assert p.db.get("tasks", gate)["status"] == "READY"
    owner = workbench_roles.board(p.db, p.pid, "OWNER")
    assert owner["execution"]["isolated_close"]["task"] == gate and len(owner["execution"]["isolated_reviews"]) == 2
    [archived] = [m for m in owner["archived_messages"] if m["id"] == mid]
    assert {k: v for k, v in archived.items() if k not in ("from_role", "to_role")} == before["engineering"]["messages"][mid]
    snap = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, snap)
    return ids


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
def test_expired_gate_can_resume_intact_after_lost_close(ready, developing, monkeypatch):
    p = developing
    ids = resume_gate(p, monkeypatch)
    for index, actor in [(5, 0), (8, 1), (11, 2), (12, 0)]:
        order = ids[index]
        assert take(p, f"seat-{actor}", CLAIM, ticket=order)["phase"] == "RUNNING"
        if index == 12:
            ask(p, "seat-0", "根协调者", "lead")
        result = take(p, f"seat-{actor}", submit("accept"), ticket=order)
        if index == 12:
            assert "originals" not in p.called[-1] and "paths" not in p.called[-1]
        assert result["phase"] == "SUBMITTED", result.get("reason")
        assert judge(p, order) == "DONE"
    assert board(p)["project_status"] == "COMPLETED"
    native_receipt.history(p.db, state(p), checkpoint=True)
    with p.db.connect() as db_conn:
        assert db_conn.execute("SELECT COUNT(*) FROM events WHERE project_id=? "
                               "AND json_extract(data,'$.payload.operation')='reopen_accepted_order'", (p.pid,)).fetchone()[0] == 0
    with p.db.connect() as db:
        changed = db.execute("UPDATE events SET data=json_set(data,'$.payload.receipt','invalid') WHERE project_id=? "
                             "AND json_extract(data,'$.payload.operation')='isolate_close'", (p.pid,))
        assert changed.rowcount == 1
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, state(p))


def pending_correction(p, monkeypatch):
    ids = resume_gate(p, monkeypatch)
    report, target = ids[5], ids[7]
    path = "rounds/second/web/index.js"
    finding = "The feedback must precede the form in index.js"
    for tid, actor in [(ids[11], "seat-2"), (report, "seat-0")]:
        assert take(p, actor, CLAIM, ticket=tid)["phase"] == "RUNNING"
        assert take(p, actor, submit(finding), ticket=tid)["phase"] == "SUBMITTED"
        result = take(p, "seat-12", dict(action="review", conclusion="PASSED",
                      reason="Report accepted. Correct the web entry before integration."), ticket=tid)
        assert result["phase"] == "DONE"
    old = state(p)["engineering"]
    reviewed = p.db.get("attempts", p.db.get("tasks", report)["attempt_ids"][-1])
    proposal = dict(project_id=p.pid, approval=old["receipt"]["digest"], task=target, path=path,
                    sha256=sha256(b"changed").hexdigest(), report=report, review=reviewed["review_id"], finding=finding)
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref, p.team.build = "correction", "6" * 40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    return ids, proposal


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
def test_correction_requires_review_owner_exact_path_and_new_work(ready, developing, monkeypatch):
    p = developing
    ids, proposal = pending_correction(p, monkeypatch)
    target, gate, joint = ids[7], ids[8], ids[12]
    path, finding = proposal["path"], proposal["finding"]
    before = state(p)
    old = before["engineering"]
    original = p.db.get("tasks", target)
    source = p.db.get("attempts", original["attempt_ids"][-1])
    for patch in [None, {"project_id": "foreign"}, {"approval": ""}, {"path": "rounds/second/web/lessons/a.js"},
                  {"task": ids[6]}, {"sha256": "bad"}, {"review": source["review_id"]},
                  {"report": gate}, {"finding": "not in report"}, {"extra": True}]:
        monkeypatch.setenv("CEO_AGENT_CORRECTION", json.dumps({**proposal, **patch}) if patch else "")
        with pytest.raises(HTTPException):
            native_reconnect.offer(p.db, p.team, state(p))
    monkeypatch.setenv("CEO_AGENT_CORRECTION", json.dumps(proposal))
    shown, _ = native_reconnect.offer(p.db, p.team, before)
    assert shown["correction"]["path"] == path and shown["correction"]["prior_review"] == source["review_id"]
    assert shown["orders_done"] == 11 and len(shown["frozen"]) == 10 and finding not in str(shown)
    assert state(p) == before and p.db.get("tasks", target) == original
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, "different", None)
    assert len(p.prompts) == 3
    link = accept(p)
    assert len(p.prompts) == 4 and path in p.prompts[-1][-1] and finding in p.prompts[-1][-1]
    assert native_reconnect.accept(p.db, p.team, link["digest"], None) == link and len(p.prompts) == 4
    after = state(p)
    work = after["engineering"]
    assert after["bindings"].keys() == before["bindings"].keys()
    for name in ("receipt", "execution", "development_history", "acceptance_history", "message_keys"):
        assert work[name] == old[name]
    assert work["correction_history"]["original"] == "changed"
    assert p.db.get("attempts", source["attempt_id"]) == source
    assert p.db.get("reviews", source["review_id"])["conclusion"] == "PASSED"
    assert all(after["bindings"][k] == before["bindings"][k] for k in link["frozen"])
    assert [board(p)["orders"][n]["phase"] for n in (7, 8, 12)] == ["DISPATCHED", "DEPENDENCY", "DEPENDENCY"]

    def check_record():
        row = board(p)["orders"][7]
        assert row["correction_origin"] == dict(path=path, receiver=source["capability_id"],
            attempt_id=source["attempt_id"], deliveries=source["artifact_ids"], review_id=source["review_id"])
        assert row["receiver"] != source["capability_id"] and row["attempt_id"] != source["attempt_id"]
        return row

    pending = check_record()
    assert not pending["attempt_id"] and not pending["review_id"] and not pending["deliveries"]
    snap = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, snap)
    for key in ("original", "ledger", "task"):
        changed = deepcopy(after)
        changed["engineering"]["correction_history"][key] = "tampered"
        with pytest.raises(HTTPException):
            native_reconnect.validate(p.db, changed)
    with pytest.raises(HTTPException):
        take(p, "seat-1", CLAIM, ticket=gate)
    seat = "seat-6"
    assert take(p, seat, CLAIM, ticket=target)["phase"] == "RUNNING"
    assert check_record()["attempt_id"] == p.db.get("tasks", target)["attempt_ids"][-1]
    assert p.called[-1]["paths"]["write"] == [path] and finding in str(p.called[-1]["continuation"])
    assert write(p, seat, "web/index.js", "unread", ticket=target)["status"] == "REJECTED"
    assert take(p, seat, dict(action="files", read=[dict(path=path)]), ticket=target)["status"] == "APPLIED"
    assert write(p, seat, "web/lessons/a.js", "wrong", ticket=target)["status"] == "REJECTED"
    assert take(p, seat, submit("unchanged"), ticket=target)["status"] == "REJECTED"
    assert write(p, seat, "web/index.js", "corrected", ticket=target)["status"] == "APPLIED"
    assert take(p, seat, submit("actual change"), ticket=target)["phase"] == "SUBMITTED"
    assert board(p)["orders"][8]["phase"] == "DEPENDENCY"
    assert judge(p, target) == "DONE"
    assert check_record()["review_id"] != source["review_id"]
    assert p.called[-1]["record"]["native_receipt"]["previous_review_id"] == source["review_id"]
    assert p.db.get("tasks", target)["attempt_ids"][:-1] == original["attempt_ids"]
    assert p.db.get("attempts", source["attempt_id"]) == source
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, state(p))
    for tid, actor in [(gate, "seat-1"), (joint, "seat-0")]:
        assert take(p, actor, CLAIM, ticket=tid)["phase"] == "RUNNING"
        if tid == joint:
            from services.control_plane import native_deliveries

            work_order = p.db.get("tasks", joint)
            aid = work_order["attempt_ids"][-1]
            receiver = p.ids[actor]
            with pytest.raises(HTTPException):
                native_deliveries.page(p.db, state(p), receiver, work_order, aid)
            ask(p, actor, "根协调者", "lead")
            assert all("originals" not in v for v in p.called[-2:])
            assert "action=ask" in p.called[-2]["action"]
            for who, attempt in [(p.ids["seat-1"], aid), (receiver, source["attempt_id"])]:
                with pytest.raises(HTTPException):
                    native_deliveries.page(p.db, state(p), who, work_order, attempt)
            assert link["correction"]["integration_task"] == joint and joint in p.prompts[-1][-1]
            legacy = state(p)
            del legacy["engineering"]["execution_link"]["correction"]["integration_task"]
            assert not native_deliveries.due(legacy, receiver, joint, aid)
            changed = state(p)
            changed["engineering"]["execution_link"]["correction"]["path"] = "rounds/second/web/lessons/a.js"
            with pytest.raises(HTTPException):
                native_deliveries.page(p.db, changed, receiver, work_order, aid)
            monkeypatch.setattr(native_deliveries, "PAGE_CHARS", 5)
            assert take(p, actor, submit("skipped"), ticket=joint)["status"] == "REJECTED"
            assert take(p, actor, dict(action="delivery_next"), ticket=joint)["status"] == "APPLIED"
            first = p.called[-1]["originals"]
            assert first["page"] == 1 and first["more"] and "paths" not in p.called[-1]

        assert take(p, actor, submit("retested"), ticket=tid)["phase"] == "SUBMITTED"
        if tid == joint:
            assert "paths" not in p.called[-1]
            originals = p.called[-1]["originals"]
            assert not originals["more"] and originals["page"] == 2 and originals["digest"] == first["digest"]
            [part], [last] = first["parts"], originals["parts"]
            assert part["task_id"] == target and part["path"] == path and part["offset"] == 0
            assert part["text"] + last["text"] == "corrected" and last == dict(part, offset=5, text="cted")
            assert part["sha256"] == sha256(b"corrected").hexdigest()
            current = p.db.get("tasks", target)["attempt_ids"][-1]
            assert p.db.get("artifacts", part["manifest"])["attempt_id"] == current
        assert judge(p, tid) == "DONE"
        if tid == joint:
            receipt = p.called[-1]["record"]["native_receipt"]
            assert receipt["delivered_originals"] == dict(digest=originals["digest"], pages=2)
    assert board(p)["project_status"] == "COMPLETED"
    native_receipt.history(p.db, state(p), checkpoint=True)


def test_correction_validates_event_and_narrows_the_original_charter(tmp_path):
    from types import SimpleNamespace
    from services.control_plane import governance

    # Same order, same existing charter. A sibling filename still cannot be rewritten.
    target, sibling = "web/app.js", "web/index.html"
    change = dict(task="entry", path=target, prior_review="first", review="report")
    work = dict(execution=[], execution_link=dict(correction=change, digest="owner", turns=0),
                iteration=dict(sources={}))
    saved = dict(engineering=work, project_id="project", authorization="scope", calls=[])
    order = dict(task_id="entry", charter=dict(rules=dict(write=[target, sibling])))
    assert governance.iteration_stamp(saved, order, "write", target, tmp_path / "app.js") is None
    for other, path in ((order, sibling), (dict(order, task_id="other"), target)):
        with pytest.raises(HTTPException, match="confirmed correction file"):
            governance.iteration_stamp(saved, other, "write", path, tmp_path / "unwritten")

    def history(payloads):
        page = dict(next_cursor=len(payloads), latest_cursor=len(payloads), items=[
            dict(event_type="WORKBENCH_UPDATED", project_id="project", payload=p) for p in payloads])
        native_receipt.history(SimpleNamespace(events=lambda *a, **kw: page), saved)

    event = dict(operation="reopen_accepted_order", authorization="scope", task_id="entry", digest="owner",
                 prior_review="first", report_review="report")
    history([event])
    for invalid in ([], [event, event], [dict(event, digest="stale")], [dict(event, task_id="other")],
                    [dict(event, prior_review="wrong")], [dict(event, authorization="another")]):
        with pytest.raises(HTTPException):
            history(invalid)


def test_restart_resolves_only_pre_correction_attempts_against_their_original_channel(monkeypatch):
    from types import SimpleNamespace

    old = dict(mission_recovery=True, expired={"cancelled": "worker"})
    amendment = dict(correction=dict(task="worker"), mission_recovery=True, expired={}, frozen=[])
    task = dict(task_id="worker", dependencies=[], title="entry", status="READY", attempt_ids=["cancelled", "signed"])
    rows = {"cancelled": dict(status="CANCELLED"), "signed": dict(status="SUBMITTED", review_id="old-review"),
            "revised": dict(status="SUBMITTED", review_id="new-review"), "unverified": dict(status="CANCELLED")}
    for aid, row in rows.items():
        row.update(task_id="worker", attempt_id=aid)
    work = dict(iteration={"id": "current"}, receipt={"method": "WINDOWS_HELLO"}, execution_link=amendment,
                succession={}, development_history=dict(link=old, frozen=["worker"]),
                correction_history=dict(link=dict(mission_recovery=True, expired={}), task=deepcopy(task)))
    current = dict(engineering=work, stage="ACTIVE", pending=None, holds={},
                   bindings={"worker": {"handoff": {"receiver": "new"}}})
    team = SimpleNamespace(pid="project", desktop=SimpleNamespace(sha="build"), actors=["root"], launch_ref="launch")
    db = SimpleNamespace(list=lambda *args: [task])
    monkeypatch.setattr(native_checkpoint.native_planning, "verify", lambda *_: current)
    monkeypatch.setattr(native_checkpoint.planning, "live", lambda *_: None)
    monkeypatch.setattr(native_checkpoint.iteration, "previous_tasks", lambda *_: set())
    monkeypatch.setattr(native_checkpoint.delivery, "authority", lambda *_: None)
    monkeypatch.setattr(workbench_roles, "_order", lambda *_: {"phase": "DONE" if task["status"] == "DONE" else "DISPATCHED"})
    monkeypatch.setattr(native_checkpoint, "get", lambda db, table, key:
                        {"status": "ACTIVE"} if table == "projects" else rows[key])
    for phase in ("READY", "DONE"):
        if phase == "DONE":
            task.update(status=phase, attempt_ids=[*task["attempt_ids"], "revised"])
        snapshot = native_checkpoint.capture(db, team)
        native_checkpoint.restore(db, team, None, snapshot)
    task["attempt_ids"].append("unverified")
    old["expired"]["unverified"] = "worker"
    with pytest.raises(HTTPException, match="unsettled attempt"):
        native_checkpoint.capture(db, team)
