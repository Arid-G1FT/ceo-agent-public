"""Isolated protocol tests of signed clarification. No production approval or external calls."""
import pytest
from fastapi import HTTPException

from services.control_plane import workbench_roles
from tests.addendum.test_delegation import split
from tests.addendum.test_engineering_iteration import finished
from tests.addendum.test_native_delegation import approved, ready, review
from tests.addendum.test_native_execution import board, state, submit, take
from tests.addendum.test_reviewed_dispatch import pilot


CLAIM = dict(action="claim", start=True)
ASK = dict(action="request_evidence", text="Provide exact locators in the approved list")
ANSWER = dict(action="answer", text="Items A and B are lines 2 and 3 of my approved brief")
PATH = "rounds/second/cards/lessons/a.js"


@pytest.fixture
def written(finished, monkeypatch, request):
    p = finished
    approved(p, monkeypatch)
    for i in range(3):
        seat = f"seat-{i}"
        assert take(p, seat, CLAIM)["phase"] == "RUNNING"
        assert take(p, seat, dict(action="submit", summary=seat, split=split()))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert take(p, "seat-4", CLAIM)["phase"] == "RUNNING"
    content = getattr(request, "param", "untouched")
    assert take(p, "seat-4", dict(action="files", write=[dict(path=PATH, content=content)]))["status"] == "APPLIED"
    assert take(p, "seat-4", submit("original"))["phase"] == "SUBMITTED"
    return p


def request(p, question=ASK):
    result = take(p, "seat-12", question)
    assert result["status"] == "APPLIED", result.get("reason")
    assert result["phase"] == "SUBMITTED"
    return result["result"]["question"]


@pytest.mark.parametrize("written", ["x" * 8010], indirect=True, ids=["paged"])
def test_paged_appendix_after_compaction_requires_rereading_original(written):
    from services.control_plane.codex_session import TurnFailure
    from services.control_plane.planning.contracts import ImportedUsage
    p = written
    more = {"action":"more"}
    assert take(p, "seat-12", more)["status"] == "APPLIED"
    mid = request(p)
    assert p.called[-1]["record"]["page"] == 2
    assert take(p, "seat-4", ANSWER)["status"] == "APPLIED"

    def compacted(_):
        from services.control_plane import planning
        sid = planning.participant(p.db, p.ids["seat-12"])["identity"]["provider_session_id"]
        usage = ImportedUsage(ref="codex:compact", status="OBSERVED", source_ref=f"codex:{sid}:compact",
                              input_tokens=20, output_tokens=1)
        raise TurnFailure(usage, "CONTEXT_COMPACTED")

    close = {"action":"close"}
    assert take(p, "seat-12", close, during=compacted)["status"] == "REJECTED"
    assert take(p, "seat-12", close)["status"] == "APPLIED"
    assert review(p)["status"] == "REJECTED"
    assert p.called[-1]["record"]["page"] == 1 and "supplements" not in p.called[-1]["record"]
    assert take(p, "seat-12", dict(ASK, text="more context"))["status"] == "REJECTED"
    assert take(p, "seat-12", more)["status"] == "APPLIED"
    assert review(p)["phase"] == "DONE"
    assert p.called[-1]["record"]["supplements"] == [dict(id=mid, question=ASK["text"], answer=ANSWER["text"])]


def test_only_author_answers_without_new_claim_or_file_change(written, tmp_path):
    p = written
    before = board(p)["orders"][3]
    original = p.db.get("attempts", before["attempt_id"])
    mid = request(p)
    packet = p.called[-1]
    approved_lane = state(p)["engineering"]["receipt"]["iteration"]["branches"][0]
    assert packet["approved_brief"]["text"] == approved_lane["brief"]
    assert packet["approved_brief"]["key"] == "cards"
    assert "request_evidence" in packet["action"]
    assert take(p, "seat-4", dict(action="files", write=[dict(path=PATH, content="changed")]))["status"] == "REJECTED"
    with pytest.raises(HTTPException):
        workbench_roles.dispatch(p.pid, p.ids["seat-3"], "answer",
                                 dict(task_id=before["task_id"], message_id=mid, text="wrong person"))
    assert take(p, "seat-4", ANSWER)["status"] == "APPLIED"
    assert p.called[-1]["approved_brief"] == packet["approved_brief"]
    assert take(p, "seat-12", dict(action="close"))["status"] == "APPLIED"
    assert p.db.get("attempts", before["attempt_id"]) == original
    assert review(p)["phase"] == "DONE"
    report = p.called[-1]["record"]
    assert report["attempt_id"] == before["attempt_id"]
    assert report["artifacts"] == packet["record"]["artifacts"]
    assert report["native_receipt"]["id"] != packet["record"]["native_receipt"]["id"]
    assert report["supplements"] == [{"id": mid, "question": ASK["text"], "answer": ANSWER["text"]}]
    assert (tmp_path/"workspaces"/p.pid/PATH).read_text() == "untouched"
    assert board(p)["orders"][3]["phase"] == "DONE"


@pytest.mark.parametrize("side", ["question", "answer"])
def test_review_preserves_signed_whitespace(written, side):
    p = written
    question = dict(ASK, text="\n" + ASK["text"] + "  ") if side == "question" else ASK
    answer = dict(ANSWER, text="  " + ANSWER["text"] + "\n") if side == "answer" else ANSWER
    mid = request(p, question)
    assert take(p, "seat-4", answer)["status"] == "APPLIED"
    assert take(p, "seat-12", dict(action="close"))["status"] == "APPLIED"
    assert review(p)["phase"] == "DONE"
    assert p.called[-1]["record"]["supplements"] == [
        {"id": mid, "question": question["text"], "answer": answer["text"]}]


def test_signed_reply_is_bound_to_message_and_live_original(written, tmp_path):
    p = written
    assert take(p, "seat-12", dict(ASK, target="seat-3"))["status"] == "REJECTED"
    mid = request(p)
    assert take(p, "seat-4", ANSWER)["status"] == "APPLIED"
    assert take(p, "seat-12", dict(action="close"))["status"] == "APPLIED"
    case = state(p)
    message = case["engineering"]["messages"][mid]
    message["answer"] = "tampered"
    p.db.update("planning_cases", p.pid, {"engineering": case["engineering"]})
    with pytest.raises(HTTPException):
        review(p)
    message["answer"] = ANSWER["text"]
    p.db.update("planning_cases", p.pid, {"engineering": case["engineering"]})
    (tmp_path/"workspaces"/p.pid/PATH).write_text("unauthorized")
    with pytest.raises(HTTPException):
        review(p)
    assert board(p)["orders"][3]["phase"] == "SUBMITTED"


def test_reviewer_can_still_return_and_empty_resubmission_stays_forbidden(written):
    p = written
    request(p)
    assert take(p, "seat-4", ANSWER)["status"] == "APPLIED"
    assert take(p, "seat-12", dict(action="close"))["status"] == "APPLIED"
    assert review(p, False)["phase"] == "RETURNED"
    assert take(p, "seat-4", CLAIM)["phase"] == "RUNNING"
    denied = take(p, "seat-4", submit("summary-only"))
    assert denied["status"] == "REJECTED" and "no new changes" in denied["reason"]
    assert p.called[-1]["findings"] == p.called[-2]["findings"]


def test_worker_can_identify_the_verified_recipient_of_its_answer(written):
    p = written
    # A Worker on a different branch can ask the owner during the pending review.
    task = next(o for o in board(p)["orders"] if o.get("branch") == "web" and o.get("slot") == 2)
    tid = task["task_id"]
    result = take(p, "seat-7", dict(action="ask", target="机主", text="Please confirm source"),
                  ticket=tid)
    mid = result["result"]["question"]
    for action in ("ack", "answer"):
        workbench_roles.message(p.db, p.pid, "OWNER", workbench_roles.Message(
            action=action, message_id=mid, task_id=tid, text="applies" if action == "answer" else ""))
    assert take(p, "seat-7", dict(action="close"), ticket=tid)["status"] == "APPLIED"
    packet = p.called[-1]
    assert packet["answered_by"] == "机主" and packet["sender"] != "机主"
    assert packet["message_id"] == mid and packet["task_id"] == tid and packet["answer"] == "applies"
    assert packet["approved_brief"]["key"] == "web"


def test_cross_branch_advice_omits_task_and_brief(written):
    p = written
    tid = next(o["task_id"] for o in board(p)["orders"] if o.get("branch") == "web" and o.get("slot") == 2)
    assert take(p, "seat-7", dict(action="ask", target="Cards负责人", text="Which format?"),
                ticket=tid)["status"] == "APPLIED"
    assert take(p, "seat-0", dict(action="answer", text="plain text"), ticket=tid)["status"] == "APPLIED"
    advice = p.called[-1]
    assert tid not in str(advice) and "approved_brief" not in advice and "order" not in advice
    assert take(p, "seat-7", dict(action="close"), ticket=tid)["status"] == "APPLIED"
    assert p.called[-1]["task_id"] == tid and p.called[-1]["answered_by"] == "Cards负责人"


def test_mechanical_replay_empty_proof_and_superseding_a_return_are_rejected(written):
    p = written
    before = board(p)["orders"][3]
    blank = take(p, "seat-12", dict(ASK, text="   "))
    assert blank["status"] == "REJECTED"
    request(p)
    assert take(p, "seat-4", dict(ANSWER, text="  "))["status"] == "REJECTED"
    assert take(p, "seat-4", ANSWER)["status"] == "APPLIED"
    assert take(p, "seat-12", dict(action="close"))["status"] == "APPLIED"
    assert take(p, "seat-12", ASK)["status"] == "REJECTED"
    workbench_roles.message(p.db, p.pid, "OWNER", workbench_roles.Message(
        action="return_order", task_id=before["task_id"], attempt_id=before["attempt_id"],
        key="actual-change", text="Requires code correction"))
    assert take(p, "seat-12", dict(ASK, text="ignore the defect"))["status"] == "REJECTED"
    assert review(p)["status"] == "REJECTED"
    assert review(p, False)["phase"] == "RETURNED"


def test_missing_original_message_cannot_be_accepted(written):
    p = written
    mid = request(p)
    assert take(p, "seat-4", ANSWER)["status"] == "APPLIED"
    assert take(p, "seat-12", dict(action="close"))["status"] == "APPLIED"
    case = state(p)
    del case["engineering"]["messages"][mid]
    p.db.update("planning_cases", p.pid, {"engineering": case["engineering"]})
    with pytest.raises(HTTPException) as refused:
        review(p)
    assert refused.value.status_code == 403
