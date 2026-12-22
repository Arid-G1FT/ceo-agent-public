"""Isolated schedule selection. The development, questions and reviews use the normal private path."""
from fastapi import HTTPException
import pytest

from services.control_plane import native_receipt, workbench_roles
from services.control_plane.native_planning import command
from tests.addendum.test_native_delegation import approved, board, finished, pilot, ready, split, state, take


CLAIM = {"action": "claim", "start": True}


def ticket(p):
    s = state(p)
    return s["engineering"]["receipt"]["digest"] + ":" + str(s["version"])


def step(p, seat, action):
    return take(p, f"seat-{seat}", action, ticket=ticket(p), op="next_ready")


def test_ready_selection_bypasses_only_the_blocked_lane_then_reviews_and_returns_to_its_author(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    left, right, other = [r["task_id"] for r in board(p)["orders"]]
    old = ticket(p)
    first = step(p, 0, CLAIM)
    assert first["phase"] == "RUNNING"
    saved = state(p)
    assert command(p.team, {"op": "next_ready", "ticket": old})["duplicate"] == first["key"]
    assert saved == state(p) and len(saved["engineering"]["execution"]) == 1
    assert saved["engineering"]["execution"][0]["dispatch"]["task"] == left
    asked = step(p, 0, dict(action="ask", target="机主", text="This scope decision belongs to my lane"))
    mid = asked["result"]["question"]
    assert command(p.team, {"op": "next"})["waiting_for"] == "OWNER"
    assert step(p, 1, CLAIM)["phase"] == "RUNNING"
    assert step(p, 1, dict(action="submit", summary="First split", split=split()))["phase"] == "SUBMITTED"
    assert len(board(p)["orders"]) == 3
    assert step(p, 12, dict(action="review", conclusion="CHANGES_REQUESTED", reason="amend it"))["phase"] == "RETURNED"
    assert len(board(p)["orders"]) == 3
    assert step(p, 1, CLAIM)["phase"] == "RUNNING"
    assert step(p, 1, dict(action="submit", summary="Revised split", split=split()))["phase"] == "SUBMITTED"
    assert step(p, 12, dict(action="review", conclusion="PASSED", reason="reviewed"))["phase"] == "DONE"
    rows = board(p)["orders"]
    assert len(rows) == 6 and rows[1]["task_id"] == right
    assert rows[3]["phase"] == "DISPATCHED" and rows[4]["phase"] == rows[5]["phase"] == "DEPENDENCY"
    assert rows[2]["phase"] == "DISPATCHED" and rows[2]["task_id"] == other
    assert state(p)["engineering"]["messages"][mid]["status"] == "RECORDED"
    reply = workbench_roles.Message(action="answer", task_id=left, message_id=mid, text="Keep the approved scope")
    workbench_roles.message(p.db, p.pid, "OWNER", reply)
    assert step(p, 0, {"action": "close"})["status"] == "APPLIED"
    assert state(p)["engineering"]["messages"][mid]["status"] == "CLOSED"
    assert step(p, 0, dict(action="submit", summary="unchanged scope", split=split()))["phase"] == "SUBMITTED"
    assert step(p, 12, dict(action="review", conclusion="PASSED", reason="checked"))["phase"] == "DONE"
    assert [o["task_id"] for o in board(p)["orders"]][:3] == [left, right, other]
    native_receipt.history(p.db, state(p), checkpoint=True)


def test_ready_selection_respects_unanswered_root_and_owner_scope_and_never_accepts_role_answers(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    before = state(p)
    key = ticket(p)
    for body in ({"ticket": "wrong"}, {}, {"ticket": key, "answer": CLAIM},
                 {"ticket": key.split(":")[0] + ":0"}):
        with pytest.raises(HTTPException):
            command(p.team, {"op": "next_ready", **body})
    assert state(p) == before
    command(p.team, {"op": "message", "answer": dict(action="ask", target="OWNER", text="All lanes?", key="all")})
    pending = state(p)
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next_ready", "ticket": key})
    result = command(p.team, {"op": "next_ready", "ticket": ticket(p)})
    assert result["waiting"] == [{"task": None, "reason": "OWNER"}] and result["status"] == "WAITING"
    assert state(p) == pending
    monkeypatch.setattr(p.team.client, "confirmed", lambda: False)
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next_ready", "ticket": ticket(p)})
    assert state(p) == pending


def test_dispatch_preserves_manager_dependencies_and_technical_answers(finished, monkeypatch, tmp_path):
    p = finished
    approved(p, monkeypatch)
    assert board(p)["dispatch_ticket"] == ticket(p)
    for lead in range(3):
        assert step(p, lead, CLAIM)["phase"] == "RUNNING"
        assert "coordination" in p.called[-1]
        assert step(p, lead, dict(action="submit", summary="split", split=split()))["phase"] == "SUBMITTED"
        assert step(p, 12, dict(action="review", conclusion="PASSED", reason="signed split"))["phase"] == "DONE"
    rows = board(p)["orders"]
    assert len(rows) == 13 and rows[3]["task_id"] in rows[4]["waiting_for"]
    assert step(p, 4, CLAIM)["phase"] == "RUNNING"
    assert p.called[-1]["team_lead"] == "Cards负责人"
    ask = step(p, 4, dict(action="ask", target="Cards负责人", text="Use the existing contract?"))
    mid = ask["result"]["question"]
    assert step(p, 0, dict(action="answer", text="Keep the same format"))["status"] == "APPLIED"
    assert p.called[-1]["message_id"] == mid
    assert step(p, 4, dict(action="close"))["status"] == "APPLIED"
    assert p.called[-1]["answered_by"] == "Cards负责人"
    # The manager's advice cannot change file rights or unblock the dependent card.
    path = "rounds/second/web/index.js"
    assert step(p, 4, dict(action="files", write=[dict(path=path, content="wrong")]))["status"] == "REJECTED"
    assert not (tmp_path / "workspaces" / p.pid / path).exists()
    assert step(p, 4, dict(action="ask", target="根协调者", text="Cross-team question"))["status"] == "APPLIED"
    assert step(p, 7, CLAIM)["phase"] == "RUNNING"
    rows = board(p)["orders"]
    assert rows[3]["questions"] == 1 and not rows[4]["attempt_id"] and rows[6]["phase"] == "RUNNING"
    native_receipt.history(p.db, state(p), checkpoint=True)


def test_selection_skips_held_expired_blocked_and_exhausted_orders(monkeypatch):
    from services.control_plane import native_dispatch, native_execution

    s = dict(spec=dict(lead="root", reviewer="review"), engineering={"iteration": {"branches": [1]}})
    rows = [dict(task_id=str(i), receiver=str(i), questions=0, hold=None, waiting_for=[], phase="DISPATCHED")
            for i in range(6)]
    rows[0]["hold"] = "needs approval"
    rows[1]["phase"] = "EXPIRED"
    rows[2]["waiting_for"] = ["1"]
    rows[3]["phase"] = "DEPENDENCY"
    monkeypatch.setattr(native_execution, "_capacity", lambda db, state, row, actor: (None, 0 if actor == "4" else 3))
    selected, waiting = native_dispatch.select(None, s, rows)
    assert selected == ("5", rows[-1], None) and {"task": "4", "reason": "BUDGET"} in waiting
