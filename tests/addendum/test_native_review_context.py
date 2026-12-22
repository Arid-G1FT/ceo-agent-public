"""Isolated native transport. These are delivery proofs, not actual human reading or production tokens."""
from copy import deepcopy

import pytest

from services.control_plane import native_files
from tests.addendum.test_native_execution import active, finish_manager, ready, pilot, state, submit, take

CLAIM = {"action": "claim", "start": True}
MORE = {"action": "more"}
PASS = {"action": "review", "conclusion": "PASSED", "reason": "checked the originals"}


def prepare(p):
    finish_manager(p)
    assert take(p, "worker", CLAIM)["phase"] == "RUNNING"
    data = [{"path": "site/big.txt", "content": "a" * 8000 + "end"}]
    assert take(p, "worker", {"action": "files", "write": data})["status"] == "APPLIED"
    assert take(p, "worker", submit("delivery"))["phase"] == "SUBMITTED"


def test_followup_page_reuses_only_verified_same_order_originals(ready):
    p = ready
    prepare(p)
    first = take(p, "judge", MORE)
    original = p.called[-1]
    assert original["record"]["artifacts"][0]["content"]
    assert first["result"]["review_page"]["page"] == 1
    assert first["result"]["review_page"]["context"] == original["review_context"]["id"]
    nxt = take(p, "judge", PASS)
    assert nxt["phase"] == "DONE"
    second = p.called[-1]
    assert second["review_context"]["id"] == original["review_context"]["id"]
    assert second["review_context"]["previous_digest"] == original["record"]["digest"]
    assert second["record"]["excerpts"] == {"site/big.txt": "end"}
    assert all("statement" not in item for item in second["record"]["evidence"])
    assert all("content" not in item and item["sha256"] for item in second["record"]["artifacts"])
    assert second["record"]["digest"] != original["record"]["digest"]
    assert nxt["result"]["receipt_id"] == second["record"]["native_receipt"]["id"]


@pytest.mark.parametrize("field", ["actor", "task", "attempt"])
def test_other_seat_or_order_cannot_advance_the_cursor(ready, field):
    p = ready
    prepare(p)
    assert take(p, "judge", MORE)["status"] == "APPLIED"
    st = deepcopy(state(p))
    record = st["engineering"]["execution"][-1]
    record[field] = "different"
    tid = p.last
    aid = p.db.get("tasks", tid)["attempt_ids"][-1]
    assert native_files.verify_files(p.db, st, tid, aid)[1]["page"] == 1


def test_review_retry_does_not_copy_another_orders_rejection(ready):
    p = ready
    prepare(p)
    from services.control_plane import native_review_context
    previous = {"actor":"judge","status":"REJECTED","task":"old-order","attempt":"old-attempt","reason":"private"}
    assert not native_review_context.retry_reason(previous, {"task_id":p.last,"attempt_id":"new"}, None)
    assert native_review_context.retry_reason(previous, {"task_id":"old-order","attempt_id":"old-attempt"}, None) == "private"


def test_reviewer_can_reread_originals_but_cannot_sign_unread_page(pilot, monkeypatch):
    original = pilot.proposal
    def with_room_for_reread(*args, **kwargs):
        draft = original(*args, **kwargs)
        draft["plan"]["nodes"][0]["budget"]["requests"] = 7
        return draft
    pilot.proposal = with_room_for_reread
    p = active(pilot, monkeypatch)
    prepare(p)
    assert take(p, "judge", MORE)["status"] == "APPLIED"
    assert take(p, "judge", {"action": "reread"})["status"] == "APPLIED"
    assert take(p, "judge", PASS)["status"] == "REJECTED"
    packet = p.called[-1]
    assert packet["record"]["page"] == 1
    assert "previous_digest" not in packet["review_context"]
    assert packet["record"]["artifacts"][0]["content"] and packet["record"]["evidence"][0]["statement"]
    assert take(p, "judge", MORE)["status"] == "APPLIED"
    assert take(p, "judge", PASS)["phase"] == "DONE"


def test_revised_design_cannot_reuse_verified_read(ready):
    from services.control_plane import native_review_context
    p = ready
    prepare(p)
    assert take(p, "judge", MORE)["status"] == "APPLIED"
    st = state(p)
    first = deepcopy(p.called[-1])
    first["record"]["page"] = 2
    first["designs"] = {"new": "changed design"}
    order = {"task_id": p.last, "attempt_id": first["record"]["attempt_id"]}
    native_review_context.project(st, p.ids["judge"], order, first)
    assert first["review_context"]["restart_required"] and "reread" in first["action"]
