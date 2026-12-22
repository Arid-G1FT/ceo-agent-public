"""Two separate interrupted Worker reviews on the same tree. Isolated fixtures only."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.control_plane import local_workbench, native_checkpoint, native_reconnect, native_receipt, workbench_roles
from services.control_plane.planning import delivery
from tests.addendum.test_development_recovery import (
    CLAIM, accept, ask, board, bound, checkpoint, delegated, developing, expire, finished, interrupted, pilot,
    ready, reject_stored_case, returned, state, submit, take, write,
)


def judge(p, tid, passed=True):
    action = dict(action="review", conclusion="PASSED" if passed else "CHANGES_REQUESTED", reason="checked")
    return take(p, "seat-12", action, ticket=tid)["phase"]


def develop(p, tid, seat, path, text, *, inspect=False):
    assert take(p, seat, CLAIM, ticket=tid)["phase"] == "RUNNING"
    if inspect:
        read = dict(action="files", read=[dict(path="rounds/second/" + path, length=12000)])
        assert take(p, seat, read, ticket=tid)["status"] == "APPLIED"
    assert write(p, seat, path, text, ticket=tid)["status"] == "APPLIED"
    assert take(p, seat, submit(seat), ticket=tid)["phase"] == "SUBMITTED"


def second_incident(p, monkeypatch, first_returned):
    expire(p, monkeypatch)
    first = accept(p)
    if first_returned:
        assert judge(p, p.waiting, False) == "RETURNED"
        develop(p, p.waiting, "seat-10", "storage/lessons/a.js", "revised", inspect=True)
    else:
        assert take(p, "seat-12", {"action":"more"}, ticket=p.waiting)["status"] == "APPLIED"
    assert judge(p, p.waiting) == "DONE"
    ids = [row["task_id"] for row in board(p)["orders"]]
    for n, seat, file in [(4, 3, "cards/index.js"), (6, 7, "web/lessons/a.js"), (7, 6, "web/index.js")]:
        develop(p, ids[n], f"seat-{seat}", file, "changed", inspect=n != 7)
        assert judge(p, ids[n]) == "DONE"
    target = ids[10]
    develop(p, target, "seat-9", "storage/index.js", "initial")
    assert judge(p, target, False) == "RETURNED"
    develop(p, target, "seat-9", "storage/index.js", "a" * 8100)
    assert take(p, "seat-12", {"action": "more"}, ticket=target)["status"] == "APPLIED"

    def lost(packet):
        assert packet["record"]["page"] == 2
        raise HTTPException(409, "private desktop request rejected")

    with pytest.raises(HTTPException, match="private desktop request"):
        take(p, "seat-12", submit("lost"), during=lost, ticket=target)
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref = "after-second-incident"
    p.team.build = "a" * 40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    return first, target, ids


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
@pytest.mark.parametrize("first_returned", [True, False])
def test_second_review_preserves_authorities_and_completes(ready, developing, monkeypatch, first_returned):
    p = developing
    first, tid, ids = second_incident(p, monkeypatch, first_returned)
    old = state(p)
    ticket = old["engineering"]["execution"][-1]
    shown, _ = native_reconnect.offer(p.db, p.team, old)
    assert shown["orders_done"] == 8 and shown["expired"] == {}
    assert shown["interrupted_review"] == ticket and shown["previous"] == first["digest"]
    assert shown["prior_interruption"]["key"] == first["interrupted_review"]["key"]
    assert len(p.prompts) == 1 and state(p) == old
    for field in ["reserved", "actor", "task"]:
        changed = deepcopy(old)
        changed["engineering"]["execution"][-1][field] = "wrong"
        reject_stored_case(p, changed)
    changed = deepcopy(old)
    changed["engineering"]["development_history"]["messages"] = []
    reject_stored_case(p, changed)
    link = accept(p)
    assert len(p.prompts) == 2 and "上次" in p.prompts[-1][-1]
    stored = state(p)
    assert link == native_reconnect.accept(p.db, p.team, link["digest"], None) and len(p.prompts) == 2
    assert list(stored["bindings"]) == list(old["bindings"])
    assert stored["engineering"]["receipt"] == old["engineering"]["receipt"]
    for k in (p.frozen, p.waiting, p.back, tid):
        assert stored["bindings"][k] == old["bindings"][k]
        delivery.authority(p.db, p.db.get("tasks", k), stored["bindings"][k]["handoff"]["receiver"])
    ledger = stored["engineering"]["execution"]
    assert ledger[:-1] == old["engineering"]["execution"][:-1]
    assert [e for e in ledger if e["status"] == "OUTCOME_UNKNOWN"] == [
        dict(t, status="OUTCOME_UNKNOWN", charged=t["reserved"]) for t in [first["interrupted_review"], ticket]]
    owner = workbench_roles.board(p.db, p.pid, "OWNER")
    assert len(owner["execution"]["isolated_reviews"]) == 2
    assert any(m["task_id"] == p.back and m["status"] == "RECORDED" for m in owner["archived_messages"])
    assert take(p, "seat-12", {"action": "more"}, ticket=tid)["status"] == "APPLIED"
    assert p.called[-1]["record"]["page"] == 1 and p.called[-1]["record"]["more"]
    if first_returned:
        assert judge(p, tid) == "DONE"
        assert p.called[-1]["record"]["page"] == 2
    else:
        assert judge(p, tid, False) == "RETURNED"
        assert p.called[-1]["record"]["page"] == 2
        assert state(p)["bindings"][tid]["handoff"]["receiver"] == link["on_return"]["receiver"]
        develop(p, tid, "seat-9", "storage/index.js", "final revision", inspect=True)
        assert judge(p, tid) == "DONE"
        assert p.called[-1]["record"]["native_receipt"]["channel_receipt"] == link["digest"]
    saved = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, saved)
    for index, seat in [(5, 0), (8, 1), (11, 2), (12, 0)]:
        gate = ids[index]
        assert take(p, f"seat-{seat}", CLAIM, ticket=gate)["phase"] == "RUNNING"
        if index == 12:
            ask(p, "seat-0", "根协调者", "lead")
        submitted = take(p, f"seat-{seat}", submit("accept"), ticket=gate)
        assert submitted["phase"] == "SUBMITTED", submitted.get("reason")
        assert judge(p, gate) == "DONE"
    assert board(p)["project_status"] == "COMPLETED"
    native_receipt.history(p.db, state(p), checkpoint=True)
    with p.db.connect() as db:
        n = db.execute("UPDATE events SET data=json_set(data,'$.payload.receipt','different') WHERE project_id=? "
                       "AND json_extract(data,'$.payload.operation')='isolate_review' "
                       "AND json_extract(data,'$.payload.key')=?", (p.pid, first["interrupted_review"]["key"]))
        assert n.rowcount == 1
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, state(p))
