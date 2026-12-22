"""Real role/host writes, original independent review, and loopback owner reads.
Role submit is private by design: the owner HTTP API must never impersonate it.
"""
from pathlib import Path

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from tests.addendum.test_native_delegation import finished, ready
from tests.addendum.test_outcome_observations import live, plan
from tests.addendum.test_reviewed_dispatch import pilot
from tests.addendum.test_role_workbench import review, run, send_result, team


def changed_read(monkeypatch, db, aid, **diff):
    # The normal store does not allow mutation of an artifact. Return an inconsistent
    # copy only inside this fixture to model a stale restore, without changing the DB.
    read = type(db).get
    def get(store, table, key):
        value = read(store, table, key)
        return {**value, **diff} if (table, key) == ("artifacts", aid) else value
    monkeypatch.setattr(type(db), "get", get)


def test_project_version_survives_worker_review_and_owner_window(live, monkeypatch):
    p, api, path, h = live
    other = p.lab.project(dict(key="separate"))
    foreign = p.lab.submit(p.lab.claim(other.tasks["separate"], p.lab.cap("other-worker")), name="record.md")
    p.lab.review(foreign)
    foreign_id = foreign["artifact_ids"][0]
    run(p, "developer", "claim", key="first")
    run(p, "developer", "start")
    first = send_result(p)
    old = first["artifact_ids"][0]
    first_review = review(p)
    base = path + "/outcomes"
    def target(aid):
        return api.get(base + "/targets/" + aid, headers=h)
    before = target(old).json()
    assert before["target"]["review_id"] == first_review["review_id"] and before["target"]["version"] == "1"
    window = plan(before)
    assert api.post(base, headers=h, json=window).status_code == 200
    observation = dict(kind="OBSERVE", key="field-note", plan=window["key"], observed_at=now().isoformat(),
                       source="OWNER_REPORT", result="Used the first edition", next_decision="CONTINUE")
    assert api.post(base, headers=h, json=observation).status_code == 200

    run(p, "worker", "claim", p.last, key="second")
    run(p, "worker", "start", p.last)
    def submit(ref, *, actor="worker", **fields):
        item = dict(name="record.md", content="revised evidence", statement="checked again", supersedes=ref)
        return run(p, actor, "submit", p.last, key="version-two", summary="Revised", artifacts=[dict(item, **fields)])

    before_counts = {table: len(p.db.list(table)) for table in ("host_results", "artifacts", "evidence")}
    for ref, code in [(None, 422), ("", 422), ("  ", 422), (5, 422), ({}, 422), (foreign_id, 403)]:
        with pytest.raises(HTTPException) as exc:
            submit(ref)
        assert exc.value.status_code == code
    for kwargs, code in [(dict(actor="lead"), 403), (dict(name="different.md"), 409),
                         (dict(content="offline evidence"), 409)]:
        with pytest.raises(HTTPException) as exc:
            submit(old, **kwargs)
        assert exc.value.status_code == code
    assert before_counts == {table:len(p.db.list(table)) for table in before_counts}
    assert target(old).status_code == 200

    sent = submit(old)
    new = sent["artifact_ids"][0]
    assert submit(old) == sent and len(p.db.list("artifacts")) == before_counts["artifacts"] + 1
    with pytest.raises(HTTPException) as exc:
        submit(old, content="different replay")
    assert exc.value.status_code == 409
    assert target(old).status_code == 409 and target(new).status_code != 200
    with monkeypatch.context() as m:
        changed_read(m, p.db, new, supersedes=None)
        with pytest.raises(HTTPException) as exc:
            run(p, "judge", "inspect", p.last)
        assert exc.value.status_code == 403
    original = run(p, "judge", "inspect", p.last)
    item = original["artifacts"][0]
    assert (item["id"], item["version"], item["supersedes"], item["logical_artifact_id"]) == (new, "2", old, old)
    assert item["content"] == "revised evidence"
    accepted = run(p, "judge", "review", p.last, key="review-current", conclusion="PASSED",
                   reason="Checked revised original", digest=original["digest"])
    proof = target(new)
    assert proof.status_code == 200 and proof.json()["target"] == {
        "artifact_id":new, "version":"2", "sha256":item["sha256"], "review_id":accepted["review_id"]}
    assert target(old).status_code == 409
    assert api.post(base, json=window, headers=h).status_code == 409
    ledger = api.get(base, headers=h).json()
    row = next(r for r in ledger["ledger"] if r["record"]["key"] == "field-note")
    assert row["proof"] == before and row["current"]["accepted_proof_status"] == "CONFLICT"
    assert ledger["active_observation_count"] == 1 and ledger["currently_supported_observation_count"] == 0
    old_item = p.db.get("artifacts", old)
    assert Path(old_item["storage_path"]).read_text() == "offline evidence"
    assert p.db.get("attempts", first["attempt_id"])["review_id"] == first_review["review_id"]
    assert len(p.db.list("artifacts")) == before_counts["artifacts"] + 1


def test_same_name_without_revision_does_not_replace_a_delivery(live):
    p, api, path, h = live
    for actor, tid in (("developer", p.first), ("worker", p.last)):
        run(p, actor, "claim", tid, key="claim")
        run(p, actor, "start", tid)
        send_result(p, who=actor, task=tid)
        review(p, tid)
    records = p.db.list("artifacts", "project_id", p.pid)
    assert len(records) == 2 and {r["name"] for r in records} == {"record.md"}
    assert {r["version"] for r in records} == {"1"} and not any(r.get("supersedes") for r in records)
    for r in records:
        assert api.get(path + "/outcomes/targets/" + r["artifact_id"], headers=h).status_code == 200


def test_native_worker_can_reference_the_authorized_predecessor(pilot, monkeypatch):
    from tests.addendum.test_native_execution import active, board, finish_manager, submit, take
    p = active(pilot, monkeypatch)
    finish_manager(p)
    assert take(p, "worker", {"action":"claim", "start":True})["phase"] == "RUNNING"
    old = p.called[-1]["previous"][0]["artifact_id"]
    assert take(p, "worker", {"action":"files", "write":[{"path":"site/index.html","content":"new file"}]})["phase"] == "RUNNING"
    revision = submit("replacement")
    revision["artifacts"][0]["supersedes"] = old
    assert take(p, "worker", revision)["phase"] == "SUBMITTED"
    def inspect(packet):
        item = next(x for x in packet["record"]["artifacts"] if x["name"] == "report.md")
        assert (item["version"], item["logical_artifact_id"], item["supersedes"]) == ("2", old, old)
    assert take(p, "judge", dict(action="review", conclusion="PASSED", reason="Verified v2"), during=inspect)["phase"] == "DONE"
    assert board(p)["project_status"] == "COMPLETED"

def test_interrupted_revision_reconciles_exact_broker_answer_once(finished, monkeypatch):
    import sqlite3
    from services.control_plane import native_execution, native_receipt
    from services.control_plane.native_planning import command
    from tests.addendum.test_native_dispatch import CLAIM, approved, split, state, step
    from tests.addendum.test_native_execution import submit
    p = finished
    approved(p, monkeypatch)
    approve = dict(action="review", conclusion="PASSED", reason="Compared original")
    for seat in range(3):
        assert step(p, seat, CLAIM)["phase"] == "RUNNING"
        assert step(p, seat, dict(action="submit", summary="Divide work", split=split()))["phase"] == "SUBMITTED"
        assert step(p, 12, approve)["phase"] == "DONE"

    def write(seat, path):
        assert step(p, seat, CLAIM)["phase"] == "RUNNING"
        reads = p.called[-1]["previous"]
        assert step(p, seat, dict(action="files", write=[dict(path=path, content="public fixture")]))["status"] == "APPLIED"
        return reads

    write(4, "rounds/second/cards/lessons/a.js")
    assert step(p, 4, submit("upstream"))["phase"] == "SUBMITTED"
    assert step(p, 12, approve)["phase"] == "DONE"
    dependencies = write(3, "rounds/second/cards/index.js")
    old = next(a["artifact_id"] for a in dependencies if a["name"] == "report.md")
    answer = submit("revision")
    answer["artifacts"][0]["supersedes"] = old

    def stop_after_submission(*args):
        raise sqlite3.OperationalError("synthetic stop before broker settlement")
    with monkeypatch.context() as m:
        m.setattr(native_execution, "_finish", stop_after_submission)
        with pytest.raises(sqlite3.OperationalError, match="synthetic stop"):
            step(p, 3, answer)
    pending = state(p)["engineering"]["execution"][-1]
    calls = len(p.called)
    results = len(p.db.list("host_results"))
    request = dict(op="reconcile_request", ticket=pending["key"])
    revised = p.db.list("artifacts", "supersedes", old)[0]
    with monkeypatch.context() as m:
        changed_read(m, p.db, revised["artifact_id"], logical_artifact_id="different-family")
        assert command(p.team, request)["reason"] == "UNCERTAIN_DELIVERY"
        assert len(p.called) == calls and state(p)["engineering"]["execution"][-1] == pending
    assert command(p.team, request)["status"] == "RECONCILED"
    assert command(p.team, request)["status"] == "ALREADY_RECORDED"
    assert len(p.called) == calls and len(p.db.list("host_results")) == results
    revisions = p.db.list("artifacts", "supersedes", old)
    assert len(revisions) == 1 and revisions[0]["version"] == "2"
    assert step(p, 12, approve)["phase"] == "DONE"
    native_receipt.history(p.db, state(p), checkpoint=True)
