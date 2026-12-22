"""Development restart. Isolated native fixtures only. No production identities or approvals."""
from copy import deepcopy
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from packages.contracts import schemas
from services.control_plane import local_workbench, native_checkpoint, native_reconnect, workbench_roles
from services.control_plane.native_planning import command
from services.control_plane.planning import delivery
from tests.addendum.test_delegated_recovery import delegated
from tests.addendum.test_engineering_iteration import finished
from tests.addendum.test_native_delegation import ask, review
from tests.addendum.test_native_execution import active, board, state, submit, take
from tests.addendum.test_native_mission_recovery import CLAIM, interrupted
from tests.addendum.test_native_reconnect import bound, checkpoint, returned
from tests.addendum.test_reviewed_dispatch import pilot


@pytest.fixture
def ready(request, monkeypatch, lab):
    if getattr(request, "param", None) != "uncapped":
        p = request.getfixturevalue("pilot")
        p.spec["execution_budget"] = {"requests": 200, "tokens": 200000}
        return active(p, monkeypatch)
    # Reuse the approved, unlimited renewal fixture. Only the input proposal and transport are fixtures.
    from tests.addendum import test_desktop_controls, test_native_delegation
    from tests.addendum.plan_case import Pilot
    from services.control_plane.store import Store
    p = request.getfixturevalue("returned")
    p.db = Store(str(p.db.path))
    p.team = p.old
    p.instance, p.lab = p.team.instance, lab
    p.ids.update(lead=p.team.actors[0], developer=p.team.actors[1], worker=p.team.actors[2], judge=p.team.actors[3])
    p.first, p.last = state(p)["bindings"]
    p.base = dict(summary="scope", mechanisms=["source"], rationale="iteration", evidence=["brief"], risks=["test"])
    p.triage = lambda *args, **kwargs: Pilot.triage(p, *args, **kwargs)
    p.team.live = lambda: p.team.client.confirmed()
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    monkeypatch.setattr(test_desktop_controls, "BUILD", p.team.build)
    proposal = test_native_delegation.proposal

    def unlimited(*args):
        data = proposal(*args)
        for node in data["plan"]["nodes"]:
            node["budget"] = {"requests": None, "tokens": None}
        return data

    monkeypatch.setattr(test_native_delegation, "proposal", unlimited)
    return p


def write(p, seat, file, data, **opts):
    return take(p, seat, {"action": "files", "write": [{"path": "rounds/second/" + file, "content": data}]}, **opts)


def accept(p):
    preview, _ = native_reconnect.offer(p.db, p.team, state(p))
    return native_reconnect.accept(p.db, p.team, preview["digest"], None)


@pytest.fixture
def developing(delegated, monkeypatch, tmp_path, request):
    p = delegated
    accept(p)
    p.prompts.clear()
    p.root = tmp_path / "workspaces" / p.pid / "rounds/second"
    # A completed Worker, a returned Worker with no new file since re-claim,
    # and a Worker with a draft and no submission.
    p.frozen, p.back, _, p.partial = [r["task_id"] for r in board(p)["orders"][3:7]]
    assert take(p, "seat-4", CLAIM)["phase"] == "RUNNING"
    assert write(p, "seat-4", "cards/lessons/a.js", "approved")["status"] == "APPLIED"
    assert take(p, "seat-4", submit("cards"))["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"
    assert take(p, "seat-3", CLAIM)["phase"] == "RUNNING"
    assert write(p, "seat-3", "cards/index.js", "first")["status"] == "APPLIED"
    assert take(p, "seat-3", submit("index"))["phase"] == "SUBMITTED"
    assert review(p, False)["phase"] == "RETURNED"
    assert take(p, "seat-3", CLAIM)["phase"] == "RUNNING"
    assert take(p, "seat-3", {"action": "ask", "target": "机主", "text": "Private request"})["status"] == "APPLIED"
    mid = next(iter(state(p)["engineering"]["messages"]))
    for action, text in (("ack", ""), ("answer", "Private scope clarification")):
        workbench_roles.message(p.db, p.pid, workbench_roles.OWNER, workbench_roles.Message(
            action=action, task_id=p.back, message_id=mid, text=text))
    assert take(p, "seat-3", {"action": "close"})["status"] == "APPLIED"
    assert take(p, "seat-3", {"action":"ask", "target":"机主", "text":"Confirm evidence"})["status"] == "APPLIED"
    assert take(p, "seat-7", CLAIM, ticket=p.partial)["phase"] == "RUNNING"
    assert write(p, "seat-7", "web/lessons/a.js", "fragment", ticket=p.partial)["status"] == "APPLIED"
    incident = getattr(request, "param", None)
    if incident in ("interrupted_review", "interrupted_reread", "interrupted_retry", "interrupted_first"):
        p.waiting = board(p)["orders"][9]["task_id"]
        assert take(p, "seat-10", CLAIM, ticket=p.waiting)["phase"] == "RUNNING"
        assert write(p, "seat-10", "storage/lessons/a.js", "x"*8050, ticket=p.waiting)["status"] == "APPLIED"
        assert take(p, "seat-10", submit("storage"), ticket=p.waiting)["phase"] == "SUBMITTED"
        if incident != "interrupted_first":
            assert take(p, "seat-12", {"action": "more"}, ticket=p.waiting)["status"] == "APPLIED"

        if incident in ("interrupted_reread", "interrupted_retry"):
            assert take(p, "seat-12", {"action": "reread"}, ticket=p.waiting)["status"] == "APPLIED"
        if incident == "interrupted_retry":
            rejected = take(p, "seat-12", dict(action="review", conclusion="PASSED", reason="unread"),
                            ticket=p.waiting)
            assert rejected["status"] == "REJECTED" and rejected["reason"]

        def lost(packet):
            assert packet["record"]["page"] == (2 if incident == "interrupted_review" else 1)
            if incident in ("interrupted_reread", "interrupted_retry"):
                assert packet["record"]["more"] and "previous_digest" not in packet["review_context"]
            if incident == "interrupted_retry":
                assert packet["correction"] == rejected["reason"]
            raise HTTPException(409, "private desktop request rejected")

        with pytest.raises(HTTPException) as exc:
            take(p, "seat-12", submit("interrupted"), during=lost, ticket=p.waiting)
        assert exc.value.status_code == 409
    p.old_state = state(p)
    p.old_ids = dict(p.ids)
    p.dead = {r["attempt_id"]: r["task_id"] for r in board(p)["orders"] if r["phase"] == "RUNNING"}
    assert set(p.dead.values()) == {p.back, p.partial}
    p.later = max(datetime.fromisoformat(p.db.get("attempts", aid)["lease_expires_at"]) for aid in p.dead)
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref = "after-incident"
    p.team.build = "9"*40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    return p


def expire(p, monkeypatch):
    monkeypatch.setattr(schemas, "now", lambda: p.later + timedelta(seconds=1))


def test_same_tree_recovered_without_renaming_previous_authors(developing, monkeypatch):
    p = developing
    before = p.old_state
    work = before["engineering"]
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, before)
    assert not p.prompts
    expire(p, monkeypatch)
    shown, _ = native_reconnect.offer(p.db, p.team, before)
    assert shown["development_recovery"] and shown["expired"] == p.dead
    assert shown["orders_done"] == 4 and shown["approval"] == work["receipt"]["digest"]
    assert shown["pending_questions"] == 1 and len(shown["inherited_files"]) == 2
    assert "Private scope clarification" not in str(shown) and "Confirm evidence" not in str(shown)
    assert len(shown["orders"]) == len(before["bindings"])
    assert shown["previous"] == work["execution_link"]["digest"]
    with pytest.raises(HTTPException):
        command(p.team, {"op":"next", "ticket":p.back})
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, shown["previous"], None)
    assert not p.prompts and state(p) == before
    saved = accept(p)
    assert saved == native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert len(p.prompts) == 1 and "过期" in p.prompts[0][-1] and "原作者" in p.prompts[0][-1]
    assert "Private scope clarification" in p.prompts[0][-1]
    current = state(p)
    for key in ("prior_rounds", "spec", "authorization", "calls", "proposal", "decision", "approval", "activation"):
        assert current[key] == before[key]
    for key in ("initial_bindings", "dispatch_history", "receipt", "execution", "iteration",
                "scope", "succession", "returns", "started"):
        assert current["engineering"][key] == work[key]
    assert current["bindings"][p.frozen] == before["bindings"][p.frozen]
    assert list(current["bindings"]) == list(before["bindings"])
    for aid in p.dead:
        attempt = p.db.get("attempts", aid)
        order = p.db.get("host_work_orders", aid)["order"]
        assert attempt["status"] == "CANCELLED" and not attempt["lease_expires_at"]
        assert attempt["fencing_token"] != order["fencing_token"]
    owner = workbench_roles.board(p.db, p.pid, "OWNER")
    assert any(m["status"] == "RECORDED" and m["task_id"] == p.back for m in owner["archived_messages"])
    assert not owner["messages"]
    with pytest.raises(HTTPException):
        delivery.authority(p.db, p.db.get("tasks", p.back), p.old_ids["seat-3"])
    snapshot = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, snapshot)
    for i, branch in enumerate(("cards", "web", "storage")):
        for slot, file in ((2, "lessons/a.js"), (1, "index.js")):
            if (i,slot) == (0,2):
                continue
            seat = f"seat-{2 + 3*i + slot}"
            path = f"{branch}/{file}"
            assert take(p, seat, CLAIM)["phase"] == "RUNNING"
            inherited = (i,slot) in ((0,1),(1,2))
            if inherited:
                old = p.called[-1]["continuation"]
                if seat == "seat-3":
                    assert old["owner_answers"][0]["answer"] == "Private scope clarification"
                    assert len(old["pending"]) == 1 and "answer" not in old["pending"][0]
                else:
                    assert not old["owner_answers"] and not old["pending"]
                assert old["previous_receiver"] == p.old_ids[seat] and old["files"] == ["rounds/second/" + path]
                assert take(p, seat, submit("no work"))["status"] == "REJECTED"
                read = {"action": "files", "read": [{"path":"rounds/second/" + path}]}
                assert write(p, seat, path, "before inspection")["status"] == "REJECTED"
                assert take(p, seat, {"action": "files", "read": [dict(read["read"][0], length=1)]})["status"] == "APPLIED"
                assert write(p, seat, path, "partial inspection")["status"] == "REJECTED"
                assert take(p, seat, read)["status"] == "APPLIED"
            assert write(p, seat, path, "new " + seat)["status"] == "APPLIED"
            assert take(p, seat, submit(seat))["phase"] == "SUBMITTED"
            assert review(p)["phase"] == "DONE"
            if inherited:
                assert p.called[-1]["continuation"] == old
            else:
                assert "continuation" not in p.called[-1]
        assert take(p, f"seat-{i}", CLAIM)["phase"] == "RUNNING"
        assert take(p, f"seat-{i}", submit(branch))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert take(p, "seat-0", CLAIM)["phase"] == "RUNNING"
    ask(p, "seat-0", "根协调者", "lead")
    assert take(p, "seat-0", submit("integration"))["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"
    assert board(p)["project_status"] == "COMPLETED" and len(p.prompts) == 1
    assert (p.root / "cards/lessons/a.js").read_text() == "approved"
    # An upgrade cannot authorize operations under old seats or invalidate authentic archived evidence.
    from services.control_plane.planning.iteration import Iteration, _evidence
    from tests.addendum.test_engineering_iteration import request
    next_round = Iteration.model_validate(dict(request()["answer"], id="third", sources=["rounds/second/cards/index.js"]))
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", "d" * 40)
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, state(p))
    assert set(_evidence(p.db, state(p), next_round)) == set(next_round.sources)


def reject_stored_case(p, altered):
    original = state(p)
    p.db.put("planning_cases", altered)
    try:
        assert state(p) == altered
        with pytest.raises(HTTPException):
            native_reconnect.offer(p.db, p.team, state(p))
    finally:
        p.db.put("planning_cases", original)


def test_private_question_needs_actual_transition_events(developing, monkeypatch):
    p = developing
    expire(p, monkeypatch)
    case = state(p)
    m = next(m for m in case["engineering"]["messages"].values() if m["status"] == "RECORDED")
    m.update(status="CLOSED", answer="fabricated", ack_at=m["created_at"], answer_at=m["created_at"],
             close_at=m["created_at"])
    reject_stored_case(p, case)
    assert not p.prompts
    with p.db.connect() as db:
        removed = db.execute("DELETE FROM events WHERE project_id=? AND json_extract(data, '$.payload.operation')='answer'"
                             " AND json_extract(data, '$.payload.record')=?", (p.pid, next(iter(case["engineering"]["messages"]))))
        assert removed.rowcount == 1
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, state(p))


def test_fail_closed_on_changed_source_files_unsettled_or_wrong_seat(developing, monkeypatch):
    p = developing
    expire(p, monkeypatch)
    case = state(p)
    active = case["engineering"]
    shown, _ = native_reconnect.offer(p.db, p.team, case)
    for path in ("web/lessons/a.js", "cards/lessons/a.js", "cards/index.js", p.root.parents[1] / "site/index.html"):
        file = p.root/path
        content = file.read_bytes()
        file.write_bytes(content + b"!")
        with pytest.raises(HTTPException):
            native_reconnect.offer(p.db, p.team, case)
        file.write_bytes(content)
    stray = p.root/"extra.txt"
    stray.write_text("unknown")
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, case)
    stray.unlink()
    question = next(iter(active["messages"]))
    for path, value in (
        (("authorization",), "x" * 64),
        (("revoked",), True),
        (("engineering", "messages", question, "text"), "forged"),
        (("engineering", "execution", -1, "status"), "RESERVED"),
        (("engineering", "execution_link", "turns"), 0),
        (("engineering", "dispatch_history", "bindings", p.frozen, "stamp"), "wrong"),
        (("bindings", p.back, "handoff", "receiver"), p.ids["seat-3"]),
        (("engineering", "receipt", "scope"), "extra"),
    ):
        sample = deepcopy(case)
        child = sample
        for name in path[:-1]:
            child = child[name]
        child[path[-1]] = value
        reject_stored_case(p, sample)
    worker = p.team.actors[4]
    p.team.actors[4] = active["dispatch_history"]["link"]["actors"][4]
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, case)
    p.team.actors[4] = worker
    assert not p.prompts and state(p) == case
    # Changes between the preview and the owner confirmation cannot acquire a new authorization.
    from services.control_plane import windows_consent
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: stray.write_text("during"))
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert state(p) == case
    assert all(p.db.get("attempts", aid)["status"] == "RUNNING" for aid in p.dead)


def test_recovery_cannot_rewrite_archive_or_be_repeated_without_authority(developing, monkeypatch):
    p = developing
    expire(p, monkeypatch)
    accept(p)
    saved = state(p)
    for key in ("bindings", "link", "messages"):
        altered = deepcopy(saved)
        altered["engineering"]["development_history"][key] = {}
        with pytest.raises(HTTPException):
            native_reconnect.validate(p.db, altered)
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref = "one-more"
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, saved)
    assert state(p) == saved and len(p.prompts) == 1


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review"), ("uncapped", "interrupted_reread"),
                                              ("uncapped", "interrupted_retry")], indirect=True)
def test_isolate_exact_unresolved_read_and_start_review_again(ready, developing, monkeypatch):
    p = developing
    case = p.old_state
    original = case["engineering"]["execution"][-1]
    assert original["status"] == "RESERVED" and original["task"] == p.waiting
    expire(p, monkeypatch)
    for field, value in (("task", p.back), ("reserved", 0), ("actor", p.old_ids["seat-10"]), ("attempt", "")):
        altered = deepcopy(case)
        altered["engineering"]["execution"][-1][field] = value
        reject_stored_case(p, altered)
    if case["engineering"]["execution"][-2]["status"] == "REJECTED":
        for field, value in (("actor", p.old_ids["seat-10"]), ("task", p.back), ("attempt", "another"),
                             ("reason", "changed correction")):
            altered = deepcopy(case)
            altered["engineering"]["execution"][-2][field] = value
            reject_stored_case(p, altered)
    elif case["engineering"]["execution"][-2]["action"] == "reread":
        for offset, field, value in ((-3, "actor", p.old_ids["seat-10"]), (-3, "task", p.back),
                                     (-3, "attempt", "another"), (-1, "prompt", "not-first-page")):
            altered = deepcopy(case)
            altered["engineering"]["execution"][offset][field] = value
            reject_stored_case(p, altered)
        altered = deepcopy(case)
        altered["engineering"]["execution"][-3]["result"]["review_page"]["original"] = "changed-version"
        reject_stored_case(p, altered)
    assert p.prompts == []
    shown, _ = native_reconnect.offer(p.db, p.team, case)
    assert shown["interrupted_review"] == original
    assert accept(p)["digest"] == shown["digest"]
    assert len(p.prompts) == 1 and "用量未知" in p.prompts[0][-1]
    saved = state(p)
    assert saved["bindings"][p.waiting] == case["bindings"][p.waiting]
    entry = saved["engineering"]["execution"][-1]
    assert entry["key"] == original["key"] and entry["charged"] == original["reserved"]
    assert entry["status"] == "OUTCOME_UNKNOWN" and "usage" not in entry and "result" not in entry
    row = board(p)["orders"][9]
    assert row["phase"] == "SUBMITTED" and not row["review_id"]
    assert board(p)["execution"]["unmeasured"] >= original["reserved"]
    assert take(p, "seat-12", dict(action="review", conclusion="PASSED", reason="unread"),
                ticket=p.waiting)["status"] == "REJECTED"
    assert p.called[-1]["record"]["page"] == 1
    assert take(p, "seat-12", dict(action="more"), ticket=p.waiting)["status"] == "APPLIED"
    assert take(p, "seat-12", dict(action="review", conclusion="PASSED", reason="rechecked"),
                ticket=p.waiting)["phase"] == "DONE"
    report = p.called[-1]["record"]
    assert report["page"] == 2 and report["native_receipt"]["claimant"] == p.old_ids["seat-10"]
    assert p.db.get("reviews", board(p)["orders"][9]["review_id"])["reviewer_id"] == p.ids["seat-12"]
    assert state(p)["engineering"]["execution"][-4] == entry
    with p.db.connect() as db:
        changed = db.execute("UPDATE events SET data=json_set(data,'$.payload.receipt','wrong') WHERE project_id=?"
                             " AND json_extract(data, '$.payload.operation')='isolate_review'", (p.pid,))
        assert changed.rowcount == 1
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, state(p))


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_first")], indirect=True)
def test_unknown_first_review_is_not_an_acknowledged_reread(ready, developing, monkeypatch):
    p = developing
    expire(p, monkeypatch)
    ticket = state(p)["engineering"]["execution"][-1]
    with pytest.raises(HTTPException, match="not a paginated review"):
        native_reconnect.offer(p.db, p.team, p.old_state)
    assert state(p)["engineering"]["execution"][-1] == ticket and ticket["status"] == "RESERVED"
    assert not p.db.list("reviews", "attempt_id", ticket["attempt"]) and p.prompts == []


@pytest.mark.parametrize("developing", ["interrupted_review"], indirect=True)
def test_unknown_charge_never_releases_a_limited_budget(developing, monkeypatch):
    p = developing
    expire(p, monkeypatch)
    before = state(p)["engineering"]["execution"][-1]
    accept(p)
    assert board(p)["execution"]["unmeasured"] >= before["reserved"]
    with pytest.raises(HTTPException, match="budget exhausted"):
        take(p, "seat-12", dict(action="more"), ticket=p.waiting)
    assert board(p)["orders"][9]["phase"] == "SUBMITTED"
    assert state(p)["engineering"]["execution"][-1]["status"] == "OUTCOME_UNKNOWN"


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
def test_only_signed_return_unfreezes_same_slot_and_only_original_reads_count(ready, developing, monkeypatch):
    p = developing
    expire(p, monkeypatch)
    link = accept(p)
    tid = p.waiting
    original = p.old_state["bindings"][tid]
    assert state(p)["bindings"][tid] == original
    rejected = dict(action="review", conclusion="CHANGES_REQUESTED", reason="shorten the long answer")
    assert take(p, "seat-12", rejected, ticket=tid)["phase"] == "RETURNED"
    row = board(p)["orders"][9]
    assert row["receiver"] == p.ids["seat-10"] and row["receiver"] != original["handoff"]["receiver"]
    assert link["on_return"]["receiver"] == row["receiver"] and "正式退回" in p.prompts[0][-1]
    assert state(p)["engineering"]["development_history"]["bindings"][tid] == original
    with pytest.raises(HTTPException):
        delivery.authority(p.db, p.db.get("tasks", tid), p.old_ids["seat-10"])
    assert take(p, "seat-10", CLAIM, ticket=tid)["phase"] == "RUNNING"
    path = "storage/lessons/a.js"
    assert p.called[-1]["continuation"]["files"] == ["rounds/second/" + path]
    read = dict(action="files", read=[dict(path="rounds/second/" + path, length=10000)])
    assert write(p, "seat-10", path, "unread", ticket=tid)["status"] == "REJECTED"
    assert take(p, "seat-10", read, ticket=tid)["status"] == "APPLIED"
    for content in ("short", "longer again"):
        assert write(p, "seat-10", path, content, ticket=tid)["status"] == "APPLIED"
        assert take(p, "seat-10", read, ticket=tid)["status"] == "APPLIED"
    assert take(p, "seat-10", submit("corrected"), ticket=tid)["phase"] == "SUBMITTED"
    accepted = dict(action="review", conclusion="PASSED", reason="verified")
    assert take(p, "seat-12", accepted, ticket=tid)["phase"] == "DONE"
    receipt = p.called[-1]["record"]["native_receipt"]
    assert receipt["claimant"] == p.ids["seat-10"] and receipt["previous_review_id"] == row["review_id"]
    assert receipt["previous_attempt_id"] == link["interrupted_review"]["attempt"]
    assert receipt["channel_receipt"] == link["digest"]
    assert len(p.prompts) == 1


def test_first_modification_ends_the_original_inspection_window():
    from services.control_plane.native_development_recovery import check_reads
    packet = {"continuation": {"files": ["a"]}}

    def read(n):
        return dict(action="files", status="APPLIED", attempt="id", result={"examined": [["a", 0, n, n]]})

    changed = dict(action="files", status="APPLIED", attempt="id", result={"written": {"a": "new"}})
    log = [read(100), dict(action="files", status="APPLIED", attempt="id",
                           result={"examined": [["a", 500, 500, 100]]}), changed, read(50)]
    case = {"engineering": {"execution": log}}
    check_reads(case, packet, "id")
    log.pop(0)
    with pytest.raises(HTTPException):
        check_reads(case, packet, "id")


def test_disconnected_iteration_cannot_mutate_pending_owner_question(developing, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane import windows_consent
    from services.control_plane.main import create_app

    p = developing
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, p.team.build, p.instance)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    path = "/api/v1/workbench/projects/" + p.pid
    headers = {"Origin": "http://127.0.0.1:7100", "X-Workbench-Window": "b6436a1d-3be0-420a-bc30-a5b285b52154"}
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    assert client.post(path + "/unlock", json={}, headers=headers).status_code == 200
    before = state(p)
    m = next(m for m in before["engineering"]["messages"].values() if m["status"] == "RECORDED")
    body = dict(action="ack", task_id=p.back, message_id=m["id"])
    assert client.post(path + "/messages", json=body, headers=headers).status_code == 403
    assert state(p) == before
