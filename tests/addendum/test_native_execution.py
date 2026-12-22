"""Synthetic transport for negative tests only. No model, real account or production project."""
import json

from fastapi import HTTPException
import pytest

from services.control_plane import governance, planning
from services.control_plane.codex_session import Reply, TurnFailure
from services.control_plane.native_planning import command
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_desktop_controls import installed, preview, sign
from tests.addendum.test_reviewed_dispatch import pilot, verified


def state(p):
    return p.db.get("planning_cases", p.pid)


def active(p, monkeypatch):
    team = installed(p)
    verified(monkeypatch, lambda *a: None)
    sign(p, team, preview(p, team))
    p.team = team
    p.first, p.last = state(p)["bindings"]
    p.called = []
    return p


@pytest.fixture
def ready(pilot, monkeypatch):
    return active(pilot, monkeypatch)


def board(p):
    return command(p.team, {"op": "board"})


def take(p, who, reply, *, used=20, during=None, number=None, ticket=None, op="next"):
    sid = planning.participant(p.db, p.ids[who])["identity"]["provider_session_id"]
    def turn(thread, packet):
        p.called.append(packet)
        assert thread == sid and "lease_id" not in str(packet) and "fencing_token" not in str(packet)
        assert state(p)["engineering"]["execution"][-1]["status"] == "RESERVED"
        if during:
            during(packet)
        turn_id = str(number or len(p.called))
        usage = ImportedUsage(status="OBSERVED", input_tokens=used, output_tokens=1, ref="codex:"+turn_id,
                              source_ref=f"codex:{thread}:{turn_id}")
        if reply == "failure":
            raise TurnFailure(usage)
        return Reply(turn_id, reply, usage)
    p.team.client.turn = turn
    return command(p.team, {"op": op, "ticket": ticket})


def submit(label):
    return {"action": "submit", "summary": label, "artifacts": [
        {"name": "report.md", "content": "original-"+label, "statement": "source checked"}]}


def finish_manager(p):
    result = take(p, "developer", {"action": "claim"})
    assert result["phase"] == "CLAIMED"
    assert board(p)["orders"][1]["phase"] == "DEPENDENCY"
    assert take(p, "developer", {"action": "start"})["phase"] == "RUNNING"
    assert take(p, "developer", submit("plan"))["phase"] == "SUBMITTED"
    def original(packet):
        assert "original-plan" in str(packet) and "record" in packet
    result = take(p, "judge", {"action":"review", "conclusion":"PASSED", "reason":"scope checked"}, during=original)
    assert result["phase"] == "DONE"
    assert board(p)["orders"][1]["phase"] == "DISPATCHED"


def test_claim_submit_and_review_only_from_assigned_turn(ready, tmp_path):
    p = ready
    finish_manager(p)
    assert take(p, "worker", {"action": "claim", "start": True})["phase"] == "RUNNING"
    assert "original-plan" in str(p.called[-1])
    file = {"path":"site/index.html","content":"<p>New</p>"}
    result = take(p, "worker", {"action":"files","write":[file]})
    assert result["phase"] == "RUNNING"
    assert (tmp_path / "workspaces" / p.pid / file["path"]).read_text() == file["content"]
    assert take(p, "worker", submit("site"))["phase"] == "SUBMITTED"
    def check_report(packet):
        assert "site/index.html" in str(packet) and "original-site" in str(packet)
        assert "original-plan" not in str(packet["record"])
    take(p, "judge", {"action":"review","conclusion":"PASSED","reason":"file checked"}, during=check_report)
    assert board(p)["project_status"] == "COMPLETED"
    entries = state(p)["engineering"]["execution"]
    assert len(entries) == 8 and all(r["status"] == "APPLIED" for r in entries)
    assert command(p.team, {"op":"next"})["project_status"] == "COMPLETED" and len(p.called) == 8
    assert len(p.db.list("attempts")) == len(p.db.list("reviews")) == 2
    assert not any("lease_id" in json.dumps(entry) for entry in entries)


@pytest.mark.parametrize("bad", [{"action":"claim","actor":"root"}, {"action":"claim","task_id":"forged"},
                                  {"action":"claim","key":"external"}, {"action":"review"}, {"action":"write"},
                                  {"action":"shell","command":"dir"}, "failure", None])
def test_untrusted_response_cannot_claim_or_supply_role(ready, bad):
    p = ready
    assert take(p, "developer", bad)["status"] == "REJECTED"
    assert not p.db.list("attempts")
    entry = state(p)["engineering"]["execution"][-1]
    assert entry["charged"] == 21 and entry["status"] == "REJECTED"


def test_usage_above_node_budget_blocks_claim_and_future_turns(ready):
    p = ready
    assert take(p, "developer", {"action":"claim"}, used=2500)["status"] == "OVER_LIMIT"
    with pytest.raises(HTTPException):
        command(p.team, {"op":"next"})
    assert len(p.called) == 1 and not p.db.list("attempts")
    assert state(p)["engineering"]["execution"][-1]["charged"] == 2501


def test_prepaid_turn_cannot_be_repeated_if_terminal_unknown(ready):
    p = ready
    def interrupt(packet):
        raise TimeoutError()
    with pytest.raises(TimeoutError):
        take(p, "developer", {"action":"claim"}, during=interrupt)
    with pytest.raises(HTTPException):
        command(p.team, {"op":"next"})
    assert len(p.called) == 1 and not p.db.list("attempts")
    assert state(p)["engineering"]["execution"][-1]["status"] == "RESERVED"


def test_preflight_rejects_unavailable_account_without_booking(ready):
    from services.control_plane.codex_account import AccountCheckFailure

    def blocked(_seat):
        raise AccountCheckFailure("CONNECTION_UNAVAILABLE")

    ready.team.client.preflight_turn = blocked
    with pytest.raises(AccountCheckFailure):
        command(ready.team, {"op": "next"})
    assert not state(ready)["engineering"].get("execution") and not ready.db.list("attempts")


def test_unsent_execution_releases_only_its_reservation_and_keeps_audit(ready, monkeypatch):
    from services.control_plane import native_receipt
    from services.control_plane.codex_session import TurnNotStarted

    def interrupt(_packet):
        raise TurnNotStarted("ACCOUNT_CHANGED")

    result = take(ready, "developer", {"action": "claim"}, during=interrupt)
    assert result["status"] == "NOT_STARTED" and result["failure"] == "ACCOUNT_CHANGED"
    assert not ready.db.list("attempts") and not state(ready)["engineering"]["execution"]
    native_receipt.history(ready.db, state(ready))
    events = list(native_receipt._events(ready.db, ready.pid))
    cancellation = events[-1]
    assert cancellation["payload"]["operation"] == "cancel_reserve"
    for field in ("authorization", "key", "receipt"):
        altered = {**cancellation, "payload": {**cancellation["payload"], field: "0" * 64}}
        with monkeypatch.context() as patch:
            patch.setattr(native_receipt, "_events", lambda *args: iter([*events[:-1], altered]))
            with pytest.raises(HTTPException, match="invalid unsent reservation cancellation"):
                native_receipt.history(ready.db, state(ready))
    assert take(ready, "developer", {"action": "claim"})["phase"] == "CLAIMED"
    native_receipt.history(ready.db, state(ready))


def test_upstream_failure_is_visible_without_raw_error(ready):
    def interrupted(_packet):
        raise TurnFailure(ImportedUsage(ref="codex:failed"), "UPSTREAM_UNAVAILABLE")

    result = take(ready, "developer", {"action": "claim"}, during=interrupted)
    assert result["status"] == "REJECTED" and result["failure"] == "UPSTREAM_UNAVAILABLE"
    assert board(ready)["execution"]["failure"] == "UPSTREAM_UNAVAILABLE"


def test_previously_charged_receipt_never_advances_attempt(ready):
    p = ready
    take(p, "developer", {"action":"claim"})
    assert take(p, "developer", {"action":"start"}, number=1)["status"] == "REJECTED"
    assert board(p)["orders"][0]["phase"] == "CLAIMED"


def test_revoked_worker_not_invoked_or_claimed(ready):
    p = ready
    finish_manager(p)
    governance.withdraw(p.db, p.ids["worker"])
    with pytest.raises(HTTPException):
        command(p.team, {"op":"next"})
    assert len(p.called) == 4 and len(p.db.list("attempts")) == 1


def test_authenticated_owner_question_and_sender_acknowledgement(ready):
    from services.control_plane import workbench_roles
    p = ready
    m = workbench_roles.Message(action="ask", key="q1", target=p.ids["worker"], text="Review the brief")
    inquiry = workbench_roles.message(p.db, p.pid, "OWNER", m)
    def ask(packet):
        assert "Review the brief" in str(packet)
    assert take(p, "worker", {"action":"answer","text":"Will do"}, during=ask)["status"] == "APPLIED"
    message = state(p)["engineering"]["messages"][inquiry["id"]]
    assert message["status"] == "ANSWERED" and message["answer"] == "Will do" and message["ack_at"]
    assert not p.db.list("attempts")


def test_busy_close_records_usage_once_without_fabricating_acknowledgement(ready, monkeypatch):
    import sqlite3
    from services.control_plane import workbench_roles
    p = ready
    assert take(p, "developer", {"action": "claim", "start": True})["phase"] == "RUNNING"
    asked = take(p, "developer", dict(action="ask", target="根协调者", text="What needs checking?"))
    mid = asked["result"]["question"]
    for action in ("ack", "answer"):
        body = dict(action=action, message_id=mid, task_id=p.first)
        if action == "answer":
            body["text"] = "The original delivery"
        command(p.team, dict(op="message", answer=body))
    dispatched = []

    def busy(pid, actor, verb, data):
        dispatched.append(verb)
        exc = sqlite3.OperationalError("locked")
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise exc

    monkeypatch.setattr(workbench_roles, "dispatch", busy)
    result = take(p, "developer", {"action": "close"})
    assert dispatched == ["close"] and result["status"] == "REJECTED" and result["charged"] == 21
    work = state(p)["engineering"]
    assert work["messages"][mid]["status"] == "ANSWERED"
    assert work["execution"][-1]["usage"]["status"] == "OBSERVED"
    assert len(work["execution"]) == len(p.called) == 3


def test_worker_cannot_review_or_escape_charter(ready, tmp_path):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim","start":True})
    result = take(p, "worker", {"action":"files", "write":[{"path":"site/../bad","content":"leak"}]})
    assert result["status"] == "REJECTED"
    assert not (tmp_path / "workspaces" / p.pid / "bad").exists()
    assert take(p, "worker", {"action":"review","conclusion":"PASSED"})["status"] == "REJECTED"
    assert len(p.db.list("reviews")) == 1


def test_expired_or_replaced_session_receipt_records_usage_but_cannot_start(ready):
    p = ready
    take(p, "developer", {"action":"claim"})
    def disconnect(packet):
        p.team.live = lambda: False
    result = take(p, "developer", {"action":"start"}, during=disconnect)
    assert result["status"] == "REJECTED" and state(p)["engineering"]["execution"][-1]["charged"] == 21
    assert not state(p)["engineering"].get("started")


def test_claim_does_not_allow_old_task_to_be_reviewed_after_owner_return(ready):
    p = ready
    take(p, "developer", {"action":"claim","start":True})
    take(p, "developer", submit("plan"))
    def intervenes(packet):
        order = board(p)["orders"][0]
        command(p.team, {"op":"message", "answer":{
            "action":"return_order", "key":"return", "task_id":p.first,
            "text":"Clarify acceptance criteria", "attempt_id":order["attempt_id"]}})
    verdict = {"action":"review","conclusion":"PASSED","reason":"ok"}
    assert take(p, "judge", verdict, during=intervenes)["status"] == "REJECTED"
    assert board(p)["orders"][0]["phase"] == "REWORK_REQUESTED"
    assert not p.db.list("reviews")
    verdict.update(conclusion="CHANGES_REQUESTED", reason="missing criteria")
    assert take(p, "judge", verdict)["phase"] == "RETURNED"


def test_role_must_request_copy_after_manager_acceptance_and_worker_claim(pilot, monkeypatch, tmp_path):
    from services.control_plane import native_files
    p = pilot
    source = tmp_path / "upstream"
    source.mkdir()
    (source / "main.js").write_text("current")
    (source / ".env").write_text("private")
    (source / "node_modules").mkdir()
    (source / "node_modules" / "hidden.js").write_text("dependency")
    p.spec["materials"].append({"id":"baseline", "kind":"FACT", "version":"location-only",
                                "summary":"Location D:/input/current。Immutable"})
    touched = []
    real = native_files.source_files
    def copy(path):
        assert path == "D:/input/current"
        assert board(p)["orders"][0]["phase"] == "DONE" and board(p)["orders"][1]["phase"] == "RUNNING"
        touched.append(True)
        return real(source.as_posix())
    monkeypatch.setattr(native_files, "source_files", copy)
    team = installed(p)
    team.baseline = "D:/input/current"
    verified(monkeypatch, lambda *a: None)
    sign(p, team, preview(p, team))
    p.team, p.called = team, []
    p.first, p.last = state(p)["bindings"]
    finish_manager(p)
    assert take(p,"worker", {"action":"claim"})["phase"] == "CLAIMED"
    assert not touched
    assert take(p,"worker", {"action":"start","copy":True})["phase"] == "RUNNING"
    assert touched == [True]
    output = tmp_path / "workspaces" / p.pid / "site"
    assert sorted(f.name for f in output.iterdir()) == ["main.js"]
    assert (output / "main.js").read_text() == "current"
    assert take(p,"worker", {"action":"files","write":[{"path":"site/main.js","content":"new"}]})["status"] == "APPLIED"
    assert (source / "main.js").read_text() == "current" and (output / "main.js").read_text() == "new"


@pytest.mark.parametrize("case", ["normal", "credential", "depth", "edit", "batch"])
def test_nested_file_has_the_same_secret_and_depth_checks_as_standalone_content(ready, tmp_path, case):
    from packages.contracts.secrets import contains_secret
    p = ready
    finish_manager(p)
    assert take(p, "worker", {"action": "claim", "start": True})["phase"] == "RUNNING"
    layer = {"polygons": [[[1, 2], [2, 3], [3, 1]]]}
    def write(value):
        return {"action": "files", "write": [{"path": "site/map.json", "content": json.dumps(value)}]}
    def save(packet):
        return take(p, "worker", packet)["status"]
    item = {"items": [{"stimulus": {"layers": [layer]}}]}
    valid = write(item)
    assert not contains_secret(valid["write"][0]["content"])
    path = tmp_path / "workspaces" / p.pid / "site" / "map.json"
    if case == "normal":
        assert save(valid) == "APPLIED"
        assert json.loads(path.read_text()) == item
        return
    unsafe = {
        "credential": write({"items": [{"stimulus": {"layers": [dict(layer, token="fixture")]}}]}),
        "depth": write([[[[[item]]]]]),
        "edit": {**valid, "edit": [{"path": "site/map.json", "old": "1", "new": '{"token": "fake"}'}]},
        "batch": {"action": "files", "write": [*valid["write"], {"path": "site/other", "content": "token=fixture"}]},
    }
    assert save(unsafe[case]) == "REJECTED"
    assert not path.exists()


def test_invalid_second_write_does_not_leave_a_hidden_first_write(ready, tmp_path):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim", "start":True})
    result = take(p, "worker", {"action":"files","write":[{"path":"site/partial","content":"first"},
                                                          {"path":"other/second","content":"bad"}]})
    assert result["status"] == "REJECTED"
    assert not (tmp_path / "workspaces" / p.pid / "site" / "partial").exists()


def test_live_file_hash_required_at_submission_and_independent_review(ready, tmp_path):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim", "start":True})
    take(p, "worker", {"action":"files","write":[{"path":"site/page.js","content":"actual-original"}]})
    assert take(p, "worker", submit("site"))["phase"] == "SUBMITTED"
    path = tmp_path / "workspaces" / p.pid / "site" / "page.js"
    path.write_text("changed")
    with pytest.raises(HTTPException):
        take(p, "judge", {"action":"review","conclusion":"PASSED","reason":"wrong"})
    assert len(p.called) == 7 and board(p)["orders"][1]["phase"] == "SUBMITTED"
    path.write_text("actual-original")
    def changes(packet):
        assert "actual-original" in str(packet["record"])
        path.write_text("changed again")
    result = take(p, "judge", {"action":"review","conclusion":"PASSED","reason":"ok"}, during=changes)
    assert result["status"] == "REJECTED" and len(p.db.list("reviews")) == 1


def test_actual_attempt_usage_and_board_explain_active_request(ready):
    p = ready
    def pending(packet):
        info = board(p)["execution"]
        assert info["status"] == "RESERVED" and info["requests"] == 1 and info["reserved"] == 2000
    take(p, "developer", {"action":"claim", "start":True}, during=pending)
    take(p, "developer", submit("plan"))
    info = board(p)["execution"]
    assert info["status"] == "APPLIED" and info["charged"] == 42 and info["reserved"] == 0
    attempt = p.db.list("attempts")[0]
    assert attempt["usage"]["input_tokens"] == 40 and attempt["usage"]["output_tokens"] == 2
    assert "source_ref" not in info


def test_missing_usage_does_not_invent_reading_or_repeat_call(ready):
    p = ready
    def unavailable(sid, packet):
        return Reply("missing", {"action":"claim"}, ImportedUsage(ref="codex:missing"))
    p.team.client.turn = unavailable
    assert command(p.team, {"op":"next"})["status"] == "APPLIED"
    with pytest.raises(HTTPException):
        command(p.team, {"op":"next"})
    info = board(p)["execution"]
    assert info["unmeasured"] == 2000 and info["charged"] == 2000
    assert info["requests"] == 1 and info["blocked"]


@pytest.mark.parametrize("paths", [("site/x","site/x/y"), ("site/X/y","site/x"), ("site/page","site/PAGE")])
def test_ancestor_or_case_collision_refused_before_first_write(ready, tmp_path, paths):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim", "start":True})
    result = take(p, "worker", {"action":"files", "write":[{"path":k,"content":"x"} for k in paths]})
    assert result["status"] == "REJECTED"
    assert not (tmp_path / "workspaces" / p.pid / "site").exists()


def test_interrupted_batch_never_marks_incomplete_writes_ready_for_review(ready, monkeypatch):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim", "start":True})
    original = governance.workspace_file
    def broken(order, body):
        if body.path == "site/y":
            raise OSError("interrupted")
        return original(order,body)
    monkeypatch.setattr(governance,"workspace_file",broken)
    result = take(p, "worker", {"action":"files","write":[{"path":"site/x","content":"one"},
                                                         {"path":"site/y","content":"two"}]})
    assert result["status"] == "RECONCILE"
    assert set(result["written"]) == {"site/x"} and board(p)["execution"]["blocked"]
    with pytest.raises(HTTPException):
        take(p, "worker", submit("premature"))
    assert len(p.called) == 6 and len(p.db.list("reviews")) == 1


def test_rework_needs_new_attempt_writes_and_preserves_prior_evidence(pilot, monkeypatch):
    p = pilot
    proposal = p.proposal
    def larger_allowance(*args, **kwargs):
        result = proposal(*args, **kwargs)
        # Three initial calls and six rework calls, including both charged rejected submissions.
        result["plan"]["nodes"][1]["budget"]["requests"] = 9
        return result
    monkeypatch.setattr(p, "proposal", larger_allowance)
    active(p, monkeypatch)
    finish_manager(p)
    take(p, "worker", {"action":"claim","start":True})
    original = {"action":"files", "write":[{"path":"site/page.js","content":"old"}]}
    take(p, "worker", original)
    take(p, "worker", submit("site"))
    take(p, "judge", {"action":"review","conclusion":"CHANGES_REQUESTED","reason":"revise"})
    assert take(p, "worker", {"action":"claim","start":True})["phase"] == "RUNNING"
    assert take(p, "worker", submit("stale"))["status"] == "REJECTED"
    take(p, "worker", original)
    assert take(p, "worker", submit("same bytes"))["status"] == "REJECTED"
    take(p, "worker", {"action":"files", "write":[{"path":"site/addendum.js","content":"new"}]})
    assert take(p, "worker", submit("new"))["phase"] == "SUBMITTED"
    def inspect(packet):
        assert set(packet["record"]["excerpts"]) == {"site/page.js", "site/addendum.js"}
    assert take(p, "judge", {"action":"review","conclusion":"PASSED","reason":"checked"}, during=inspect)["phase"] == "DONE"
    assert sum(t["actor"] == p.ids["worker"] for t in state(p)["engineering"]["execution"]) == 9


def test_duplicate_usage_is_not_charged_twice_or_converted_to_overrun(ready):
    p = ready
    take(p, "developer", {"action":"claim"}, used=1400)
    result = take(p, "developer", {"action":"start"}, used=1400, number=1)
    assert result["status"] == "REJECTED"
    info = board(p)["execution"]
    assert info["charged"] == 1401 and info["blocked"]
    with pytest.raises(HTTPException):
        command(p.team, {"op":"next"})


def test_task_question_must_not_run_under_a_revoked_declaration(ready):
    from services.control_plane import workbench_roles
    p = ready
    m = workbench_roles.Message(action="ask", task_id=p.last, key="question", target=p.ids["worker"], text="scope")
    workbench_roles.message(p.db, p.pid, "OWNER", m)
    governance.withdraw(p.db, p.ids["worker"])
    with pytest.raises(HTTPException):
        take(p, "worker", {"action":"answer","text":"no longer eligible"})
    assert not p.called


def test_full_submission_visible_including_final_file_and_tail(ready):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim","start":True})
    changes = [{"path":"site/p"+str(i),"content":str(i)*900+"review-tail-"+str(i)} for i in range(6)]
    take(p, "worker", {"action":"files","write":changes})
    take(p, "worker", submit("work"))
    def inspect(packet):
        assert all(f["content"] == packet["record"]["excerpts"].get(f["path"]) for f in changes)
    assert take(p, "judge", {"action":"review","conclusion":"CHANGES_REQUESTED","reason":"check"}, during=inspect)["phase"] == "RETURNED"


def test_unread_pages_cannot_be_approved(ready):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action":"claim","start":True})
    take(p, "worker", {"action":"files","write":[{"path":"site/big","content":"x"*9000+"tail"}]})
    take(p, "worker", submit("test"))
    verdict = {"action":"review","conclusion":"PASSED","reason":"finished"}
    assert take(p, "judge", verdict)["status"] == "REJECTED"
    assert len(p.db.list("reviews")) == 1
    assert take(p, "judge", {"action":"more"})["phase"] == "SUBMITTED"
    assert p.called[-1]["record"]["more"] is True
    assert p.called[-1]["record"]["page"] == 1


def test_task_question_cannot_target_unassigned_worker(ready):
    from services.control_plane import workbench_roles
    p = ready
    m = workbench_roles.Message(action="ask", task_id=p.first, key="q", target=p.ids["worker"], text="manager only")
    with pytest.raises(HTTPException):
        workbench_roles.message(p.db, p.pid, "OWNER", m)
    assert not state(p)["engineering"].get("messages")


@pytest.mark.parametrize("kind", ["snapshot", "inherited"])
def test_windows_name_alias_not_a_new_delivery(kind):
    from services.control_plane.native_files import manifest
    def entry(aid, path, digest):
        return {"task":"work","attempt":aid,"status":"APPLIED","result":{"written":{path:digest}}}
    previous = [entry("one", "site/page.js", "a")] if kind == "inherited" else []
    snapshot = {"site/page.js":"a"} if kind == "snapshot" else {}
    entries = previous + [entry("two", "site/PAGE.js", "a")]
    view = {"engineering":{"execution":entries, "snapshot":{"files":snapshot}}}
    with pytest.raises(HTTPException):
        manifest(view,"work","two")
    entries.append(entry("two", "site/Page.js", "b"))
    assert manifest(view,"work","two") == {"site/Page.js":"b"}
    entries.append(entry("two", "site/page.js", "a"))
    with pytest.raises(HTTPException):
        manifest(view,"work","two")


def test_assignee_can_request_cross_role_input_without_sending_their_work_order(ready):
    from services.control_plane import workbench_roles
    p = ready
    m = workbench_roles.Message(action="ask", task_id=p.first, key="cross", target=p.ids["worker"], text="Format?")
    workbench_roles.message(p.db, p.pid, p.ids["developer"], m)
    def only_question(packet):
        assert packet["question"] == "Format?" and "order" not in packet and p.first not in str(packet)
    assert take(p, "worker", {"action":"answer","text":"HTML"}, during=only_question)["status"] == "APPLIED"
    assert not p.db.list("attempts")
