"""Use isolated test transport and temporary work orders, never a real provider."""
import json

import pytest
from fastapi import HTTPException

from services.control_plane.host_common import fingerprint
from tests.addendum.test_native_execution import active, board, pilot, ready, state, submit, take


def submitted(p):
    assert take(p, "developer", {"action": "claim", "start": True})["phase"] == "RUNNING"
    assert take(p, "developer", submit("pm"))["phase"] == "SUBMITTED"


def test_reviewer_gets_bound_native_original_and_no_private_channel_data(pilot, monkeypatch):
    original = pilot.proposal
    def two_attempts(*args):
        draft = original(*args)
        draft['plan']['nodes'][0]['budget']['requests'] = 4
        return draft
    pilot.proposal = two_attempts
    p = active(pilot, monkeypatch)
    submitted(p)
    change = {"action": "review", "conclusion": "CHANGES_REQUESTED", "reason": "revise"}
    assert take(p, "judge", change)["phase"] == "RETURNED"
    submitted(p)
    def inspect(packet):
        record = packet["record"]
        receipt = record["native_receipt"]
        prior, aid = p.db.get("tasks", p.first)["attempt_ids"]
        assert receipt["attempt_id"] == record["attempt_id"] == aid
        assert receipt["previous_attempt_id"] == prior and receipt["round"] == 2
        assert receipt["previous_review_id"] == p.db.get("attempts", prior)["review_id"]
        assert receipt["approval"] == state(p)["engineering"]["receipt"]["digest"]
        assert receipt["receiver"] == receipt["claimant"] == receipt["submitter"] == p.ids["developer"]
        assert receipt["results"] and all(receipt["results"].values())
        assert receipt["record_digest"] == fingerprint({k: v for k, v in record.items()
                                                      if k not in ("digest", "native_receipt")})
        assert receipt["id"] == fingerprint({k: v for k, v in receipt.items() if k != "id"})
        assert [e["action"] for e in receipt["events"]] == ["claim", "start", "submit"]
        assert receipt["artifacts"] == [x["id"] for x in record["artifacts"]]
        assert receipt["evidence"] == [x["evidence_id"] for x in record["evidence"]]
        raw = json.dumps(receipt)
        assert "session_id" not in raw and "source_ref" not in raw and not any(sid in raw for sid in p.team.client.threads)
    result = take(p, "judge", {"action": "review", "conclusion": "PASSED", "reason": "verified"}, during=inspect)
    assert result["phase"] == "DONE"
    assert result["result"]["receipt_id"] == p.called[-1]["record"]["native_receipt"]["id"]


@pytest.mark.parametrize("bad", ["wrong_channel", "missing_claim", "wrong_actor", "wrong_order", "stale_start",
                                 "wrong_artifact", "foreign_evidence", "duplicate", "clock", "wrong_submit"])
def test_damaged_native_receipt_blocks_inspection_before_consuming_a_review(ready, bad):
    p = ready
    submitted(p)
    st = state(p)
    ledger = st["engineering"]["execution"]
    claim, delivery = ledger
    aid = claim["attempt"]
    if bad == "wrong_channel":
        claim["usage"]["source_ref"] = "codex:foreign:1"
    elif bad == "missing_claim":
        ledger.pop(0)
    elif bad == "wrong_actor":
        claim["actor"] = p.ids["worker"]
    elif bad == "wrong_order":
        claim["task"] = p.last
    elif bad == "stale_start":
        st["engineering"]["started"].pop(aid)
    elif bad == "wrong_artifact":
        delivery["result"]["artifacts"] = ["other"]
    elif bad == "foreign_evidence":
        evidence = p.db.get("attempts", aid)["evidence_ids"][0]
        p.db.update("evidence", evidence, {"attempt_id": "foreign"})
    elif bad == "duplicate":
        ledger.append(dict(claim))
    elif bad == "clock":
        st["engineering"]["started"][aid] = "2001-01-01T00:00:00+00:00"
    elif bad == "wrong_submit":
        delivery["key"] = "changed"
    p.db.put("planning_cases", st, expected_version=st["version"])
    with pytest.raises(HTTPException):
        take(p, "judge", {"action": "review", "conclusion": "PASSED", "reason": "ok"})
    assert len(p.called) == 2 and not p.db.list("reviews")
    assert board(p)["orders"][1]["phase"] == "DEPENDENCY"


def test_running_actor_alone_can_request_a_heartbeat(ready):
    p = ready
    assert take(p, "developer", {"action": "heartbeat"})["status"] == "REJECTED"
    assert not p.db.list("attempts")
    assert take(p, "developer", {"action": "claim", "start": True})["phase"] == "RUNNING"
    until = state(p)["spec"]["expires_at"]
    result = take(p, "developer", {"action": "heartbeat"})
    assert result["status"] == "APPLIED"
    assert result["result"] == {"attempt_id": board(p)["orders"][0]["attempt_id"], "renewed": True}
    assert "heartbeat" in p.called[-1]["renewal"] and p.called[-1]["seconds_left"] > 0
    attempt = p.db.list("attempts")[0]
    assert attempt["heartbeat_source"] == result["key"] and state(p)["spec"]["expires_at"] == until
    assert board(p)["orders"][1]["phase"] == "DEPENDENCY"


@pytest.mark.parametrize("bad", ["missing_start", "other_turn", "start_time", "claim_time", "evidence_text", "turn_charge"])
def test_verify_fresh_record_against_actual_submit_not_just_the_attempt(ready, bad):
    p = ready
    assert take(p, "developer", {"action": "claim"})["phase"] == "CLAIMED"
    assert take(p, "developer", {"action": "start"})["phase"] == "RUNNING"
    assert take(p, "developer", submit("pm"))["phase"] == "SUBMITTED"
    st = state(p)
    ledger = st["engineering"]["execution"]
    claim, start, _ = ledger
    if bad == "missing_start":
        ledger.remove(start)
    elif bad == "other_turn":
        source = start["usage"]["source_ref"].rsplit(": ", 1)[0]
        start["usage"].update(ref="codex:other", source_ref=source+":other")
    elif bad == "start_time":
        start["at"] = "2020-01-01T00:00:00Z"
    elif bad == "claim_time":
        claim["settled_at"] = "2099-01-01T00:00:00Z"
    elif bad == "turn_charge":
        start["charged"] = 0
    else:
        evidence = p.db.get("attempts", claim["attempt"])["evidence_ids"][0]
        p.db.update("evidence", evidence, {"statement": "changed"})
    p.db.put("planning_cases", st, expected_version=st["version"])
    with pytest.raises(HTTPException):
        take(p, "judge", {"action": "review","conclusion": "PASSED","reason": "read"})
    assert not p.db.list("reviews")


def test_failed_copy_preserves_acknowledged_claim_and_can_continue_to_review(pilot, monkeypatch, tmp_path):
    from services.control_plane import native_files
    from tests.addendum.test_desktop_controls import installed, preview, sign
    from tests.addendum.test_native_execution import finish_manager
    from tests.addendum.test_reviewed_dispatch import verified
    p = pilot
    original = p.proposal
    def budget(*args):
        plan = original(*args)
        plan["plan"]["nodes"][1]["budget"]["requests"] = 6
        return plan
    p.proposal = budget
    p.spec["materials"].append({"id": "baseline","kind": "FACT","version": "v1","summary": "Location D:/input/site。"})
    team = installed(p)
    team.baseline = "D:/input/site"
    verified(monkeypatch, lambda *a: None)
    sign(p, team, preview(p, team))
    p.team, p.called = team, []
    p.first, p.last = state(p)["bindings"]
    finish_manager(p)

    def missing(path):
        raise FileNotFoundError()
    monkeypatch.setattr(native_files, "source_files", missing)
    result = take(p, "worker", {"action": "claim", "start": True, "copy": True})
    assert result["status"] == "APPLIED" and result["phase"] == "RUNNING"
    assert result["result"]["pending"] == "copy" and not state(p)["engineering"].get("snapshot")
    monkeypatch.setattr(native_files, "source_files", lambda path: iter([("main.js", b"original")]))
    assert take(p, "worker", {"action": "copy"})["status"] == "APPLIED"
    assert take(p, "worker", {"action": "files","write": [{"path": "site/main.js","content": "new"}]})["status"] == "APPLIED"
    assert take(p, "worker", submit("validated"))["phase"] == "SUBMITTED"
    assert take(p, "judge", {"action": "review","conclusion": "PASSED","reason": "ok"})["phase"] == "DONE"
    assert len(p.db.get("tasks", p.last)["attempt_ids"]) == 1


def test_inspect_keeps_original_approval_and_new_reviewed_decision(ready, monkeypatch):
    from services.control_plane.native_planning import session
    from tests.addendum.test_native_execution import finish_manager
    from tests.addendum.test_reviewed_dispatch import revision
    p = ready
    run = p.run
    def scoped(action, **fields):
        with session(state(p), fields.get("actor", p.ids["lead"])):
            return run(action, **fields)
    monkeypatch.setattr(p, "run", scoped)
    tid, status = revision(p, "wording")
    assert status == "ACTIVE" and tid == p.last
    finish_manager(p)
    take(p, "worker", {"action": "claim", "start": True})
    take(p, "worker", {"action": "files","write": [{"path": "site/check.md","content": "ok"}]})
    take(p, "worker", submit("ok"))
    assert take(p, "judge", dict(action="review", conclusion="PASSED",reason="checked"))["phase"] == "DONE"
    proof = p.called[-1]["record"]["native_receipt"]
    assert proof["decision"] == state(p)["bindings"][tid]["handoff"]["decision"]
    assert proof["decision"] != proof["initial_decision"] == state(p)["decision"]


@pytest.mark.parametrize("turn,source", [("", None), ("ok", "codex:different:turn")])
def test_invalid_unmeasured_channel_cannot_claim(ready, turn, source):
    from services.control_plane.codex_session import Reply
    from services.control_plane.native_planning import command
    from services.control_plane.planning.contracts import ImportedUsage
    p = ready
    p.team.client.turn = lambda sid, packet: Reply(turn, {"action": "claim"},
            ImportedUsage(ref="codex:" + turn, source_ref=source))
    result = command(p.team, {"op": "next"})
    assert result["status"] == "REJECTED" and not p.db.list("attempts")
    assert board(p)["execution"]["unmeasured"] == 2000


def test_start_failure_retains_original_claim(ready, monkeypatch):
    from services.control_plane import workbench_roles
    p = ready
    real_dispatch = workbench_roles.dispatch

    def unavailable(pid, actor, operation, data):
        if operation == "start":
            raise HTTPException(409, "start unavailable")
        return real_dispatch(pid, actor, operation, data)

    monkeypatch.setattr(workbench_roles, "dispatch", unavailable)
    result = take(p, "developer", {"action": "claim", "start": True})
    assert result["status"] == "APPLIED" and result["phase"] == "CLAIMED"
    assert result["result"] == {"pending": "start"}
    monkeypatch.setattr(workbench_roles, "dispatch", real_dispatch)
    assert take(p, "developer", {"action": "start"})["phase"] == "RUNNING"
    assert take(p, "developer", submit("ok"))["phase"] == "SUBMITTED"
    assert take(p, "judge", dict(action="review", conclusion="PASSED", reason="ok"))["phase"] == "DONE"
    assert len(p.db.list("attempts")) == 1
