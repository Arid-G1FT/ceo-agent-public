"""Real loopback HTTP + local SQLite, synthetic roles and artifact bytes, simulated OS identity only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import socket
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx2
import pytest
import uvicorn

from packages.contracts.schemas import now
from services.control_plane import local_workbench, windows_consent
from services.control_plane.main import create_app
from tests.addendum.test_reviewed_dispatch import BUILD, pilot
from tests.addendum.test_role_workbench import review, run, send_result, team


@pytest.fixture
def live(team, tmp_path, monkeypatch):
    p = team
    dist = tmp_path / "outcome-ui"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><head></head><body>fixture</body></html>")
    app = create_app()
    local_workbench.install(app, dist, BUILD, p.instance)
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)  # OS prompt not a production attestation
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            with httpx2.Client(base_url=origin, trust_env=False) as client:
                path = f"/api/v1/workbench/projects/{p.pid}"
                h = {"Origin": origin, "X-Workbench-Window": str(uuid4())}
                assert client.post(path + "/unlock", headers=h).status_code == 200
                yield p, client, path, h
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def submitted(p, final=False):
    who, task = ("worker", p.last) if final else ("developer", p.first)
    run(p, who, "claim", task, key="claim")
    run(p, who, "start", task)
    if final:
        result = run(p, who, "submit", task, key="distinct", summary="Synthetic follow-up source",
                     artifacts=[{"name": "sample-count.txt", "content": "Reopened cases: one", "statement": "fixture"}])
    else:
        result = send_result(p, who=who, task=task)
    return result["artifact_ids"][0]


def accepted(p, api, path, h, final=False):
    item = submitted(p, final)
    if final:
        report = run(p, "judge", "inspect", p.last)
        run(p, "judge", "review", p.last, key="review", conclusion="PASSED", reason="Compared synthetic record",
            digest=report["digest"])
    else:
        review(p, p.first)
    r = api.get(path + "/outcomes/targets/" + item, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def plan(proof, key="window-one"):
    return {"kind": "PLAN", "key": key, "target": proof["target"], "goal": "Rework after delivery",
            "scope": "Synthetic completed run", "starts_at": proof["accepted_at"],
            "ends_at": (now() + timedelta(hours=1)).isoformat()}


def snapshot(db):
    return {t: db.list(t) for t in ("planning_cases", "tasks", "attempts", "reviews", "decisions", "grants")}


def test_real_project_window_feedback_is_not_delivery_or_value(live):
    p, api, path, h = live
    proof = accepted(*live)
    source = accepted(*live, final=True)
    assert p.db.get("projects", p.pid)["status"] == "COMPLETED"
    assert proof["task_id"] == p.first and proof["evidence_ids"]
    original = snapshot(p.db)
    base = path + "/outcomes"
    assert api.get(base, headers=h).json()["status"] == "UNKNOWN"
    assert api.post(base, json=plan(proof), headers=h).status_code == 200
    assert api.get(base, headers=h).json()["status"] == "UNKNOWN"
    note = {"kind": "OBSERVE", "key": "field-one", "plan": "window-one", "observed_at": now().isoformat(),
            "source": "OWNER_REPORT", "result": "One reopened case", "rework_count": 1,
            "next_decision": "ADJUST"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: api.post(base, json=note, headers=h), range(3)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert len({r.json()["record_id"] for r in responses}) == 1
    stored = responses[0].json()
    assert stored["record"]["human_minutes"] is None and stored["record"]["cost_minor_units"] is None
    assert stored["proof"] == proof
    assert api.get(base, headers=h).json()["active_observation_count"] == 1
    assert api.post(base, json=note | {"result": "different"}, headers=h).status_code == 409
    withdraw = {"kind": "WITHDRAW", "key": "wrong-note", "observation": "field-one", "reason": "Wrong cohort"}
    assert api.post(base, json=withdraw, headers=h).status_code == 200
    assert api.post(base, json=withdraw, headers=h).status_code == 200
    assert api.post(base, json=withdraw | {"key": "again"}, headers=h).status_code == 409
    history = api.get(base, headers=h).json()
    assert history["status"] == "UNKNOWN" and len(history["ledger"]) == 3
    corrected = note | {"key": "corrected", "source": "REFERENCED_MEASUREMENT",
                        "source_record": source["target"], "human_minutes": 0, "next_decision": "PENDING"}
    recorded = api.post(base, json=corrected, headers=h).json()
    assert recorded["record"]["human_minutes"] == 0 and recorded["source_proof"] == source
    import sqlite3
    from fastapi import HTTPException
    from services.control_plane.system_ops import snapshot_records
    with p.db.connect() as conn, sqlite3.connect(":memory:") as copy:
        conn.backup(copy)
        assert len(snapshot_records(copy)["outcome_records"]) == 4
        copy.execute("DELETE FROM outcome_records")
        with pytest.raises(HTTPException, match="follow-up archive"):
            snapshot_records(copy)
    assert snapshot(p.db) == original


def test_denials_are_not_observations(live):
    p, api, path, h = live
    base = path + "/outcomes"
    item = submitted(p)
    assert api.get(base + "/targets/" + item, headers=h).status_code in (403, 409)
    review(p)
    target = api.get(base + "/targets/" + item, headers=h).json()
    valid = plan(target)
    assert api.post(base, json=valid, headers={"Origin": h["Origin"]}).status_code == 403
    assert api.post(base, json=valid, headers=h | {"Origin": "http://bad.invalid"}).status_code == 403
    assert api.post(base, json=valid, headers=h | {"X-Workbench-Window": str(uuid4())}).status_code == 403
    assert api.post(base, json=valid | {"scope": "name@example.invalid"}, headers=h).status_code == 422
    assert api.post(base, json=valid | {"target": valid["target"] | {"version": "2"}}, headers=h).status_code == 409
    assert api.post(base, json=valid | {"target": valid["target"] | {"review_id": "wrong"}}, headers=h).status_code == 409
    assert api.post(base, json=valid, headers=h).status_code == 200
    pending = {"kind": "OBSERVE", "plan": valid["key"], "observed_at": now().isoformat(), "key": "a",
               "source": "REFERENCED_MEASUREMENT", "result": "A measurement"}
    assert api.post(base, json=pending, headers=h).status_code == 422
    assert api.post(base, json=pending | {"source_record": target["target"]}, headers=h).status_code == 422
    assert api.post(base, json=pending | {"source": "OWNER_REPORT", "currency": "USD"}, headers=h).status_code == 422
    assert api.post(base, json=pending | {"source": "OWNER_REPORT", "observed_at": valid["ends_at"]}, headers=h).status_code == 422
    assert api.post(base, json=pending | {"source": "OWNER_REPORT", "dispatch": True}, headers=h).status_code == 422
    assert api.post(path + "/lock", headers=h).status_code == 200
    assert api.get(base, headers=h).status_code == 403
    assert api.post(base, json=valid, headers=h).status_code == 403
    assert len(p.db.list("outcome_records")) == 1


@pytest.mark.parametrize("fault", ["revoked", "expired", "other-project", "tampered", "superseded"])
def test_fail_closed_stale_targets_and_grants(live, fault):
    p, api, path, h = live
    proof = accepted(*live)
    item = proof["target"]["artifact_id"]
    state = p.db.get("planning_cases", p.pid)
    if fault == "revoked":
        p.db.update("planning_cases", p.pid, {"revoked": True})
    elif fault == "expired":
        p.db.update("planning_cases", p.pid, {"spec": state["spec"] | {"expires_at": (now()-timedelta(days=1)).isoformat()}})
        assert api.post(path + "/unlock", headers=h).status_code == 200
    elif fault == "other-project":
        # A different authenticated project must not treat an unrelated artifact as local.
        from services.control_plane.planning import engineering
        other = engineering.register(p.db, key="other", goal="Other fixture")["project_id"]
        p.db.update("planning_cases", other, {k: state[k] for k in ("authorization", "spec", "stage")})
        path = f"/api/v1/workbench/projects/{other}"
        assert api.post(path + "/unlock", headers=h).status_code == 200
        assert api.get(path + "/outcomes/targets/" + item, headers=h).status_code == 403
    elif fault == "tampered":
        from pathlib import Path
        Path(p.db.get("artifacts", item)["storage_path"]).write_text("wrong bytes")
    else:
        p.db.insert("artifacts", {"artifact_id": "superseding-fixture", "project_id": p.pid,
                    "attempt_id": proof["attempt_id"], "logical_artifact_id": item, "version": "2"})
    result = api.post(path + "/outcomes", json=plan(proof), headers=h)
    assert result.status_code in (403, 409), result.text
    assert not p.db.list("outcome_records")

@pytest.mark.parametrize("side", ["delivery", "source"])
def test_history_is_immutable_but_read_checks_each_current_proof(live, tmp_path, monkeypatch, side):
    from pathlib import Path

    p, api, path, h = live
    base = path + "/outcomes"
    delivery = accepted(*live)
    measurement = accepted(*live, final=True)
    assert api.post(base, json=plan(delivery), headers=h).status_code == 200
    note = {"kind": "OBSERVE", "key": "actual-use", "plan": "window-one", "observed_at": now().isoformat(),
            "source": "REFERENCED_MEASUREMENT", "source_record": measurement["target"], "result": "One case"}
    assert api.post(base, json=note, headers=h).status_code == 200

    def durable():
        with p.db.connect() as conn:
            return (conn.execute("SELECT MAX(cursor), COUNT(*) FROM events").fetchone()[:],
                    p.db.list("outcome_records"), p.db.list("reviews"), p.db.list("tasks"))

    saved = durable()
    which, other = (("accepted_proof_status", "source_proof_status") if side == "delivery"
                    else ("source_proof_status", "accepted_proof_status"))

    def check(expected):
        result = api.get(base, headers=h)
        assert result.status_code == 200, result.text
        board = result.json()
        assert board["active_observation_count"] == 1
        valid = expected == "VERIFIED"
        assert board["currently_supported_observation_count"] == board["current_measurement_source_count"] == int(valid)
        assert board["status"] == ("HAS_OBSERVATIONS" if valid else "OBSERVATIONS_UNVERIFIED")
        row = next(r for r in board["ledger"] if r["record"]["key"] == "actual-use")
        assert row["proof"] == delivery and row["source_proof"] == measurement
        assert row["current"] == {which: expected, other: "VERIFIED",
                                  "basis": "REFERENCED_MEASUREMENT" if valid else "UNVERIFIED"}
        assert durable() == saved

    check("VERIFIED")
    proof = delivery if side == "delivery" else measurement
    eid = proof["evidence_ids"][0]
    initial = p.db.get("evidence", eid)
    p.db.update("evidence", eid, {"statement": "changed statement"})
    check("CONFLICT")
    assert api.post(base, json=note | {"key": "different-note"}, headers=h).status_code == 409
    assert durable() == saved
    p.db.update("evidence", eid, {"statement": initial["statement"]})
    check("VERIFIED")
    aid = proof["target"]["artifact_id"]
    original = Path(p.db.get("artifacts", aid)["storage_path"])
    aside = tmp_path / "detached-original"
    original.rename(aside)
    try:
        check("MISSING")
    finally:
        aside.rename(original)
    check("VERIFIED")
    original_bytes = original.read_bytes()
    original.write_bytes(b"changed bytes under the same archived review")
    try:
        check("CONFLICT")
    finally:
        original.write_bytes(original_bytes)
    with monkeypatch.context() as spy:
        path_open = Path.open
        def unreadable(path, *args, **kwargs):
            if path == original:
                raise PermissionError(str(path))
            return path_open(path, *args, **kwargs)
        spy.setattr(Path, "open", unreadable)
        check("UNVERIFIED")
        denied = api.get(base + "/targets/" + aid, headers=h)
        assert denied.status_code == 503 and denied.json() == {"detail": "original is not readable"}
        assert api.post(base, json=plan(proof, key="unreadable-plan"), headers=h).status_code == 503
        assert durable() == saved
    check("VERIFIED")
    original.write_bytes(b"x" * 800001)
    try:
        # An oversized original must be denied by stat, not read then rejected.
        # Instrument both legacy whole-file and bounded-stream entry points; do
        # not intercept any checks of permissions, version, or independent review.
        opened = []
        path_open, read_bytes = Path.open, Path.read_bytes

        def observed_open(path, *args, **kwargs):
            if path == original:
                opened.append("open")
            return path_open(path, *args, **kwargs)

        def observed_read(path):
            if path == original:
                opened.append("read_bytes")
            return read_bytes(path)

        with monkeypatch.context() as spy:
            spy.setattr(Path, "open", observed_open)
            spy.setattr(Path, "read_bytes", observed_read)
            check("UNVERIFIED")
            assert api.get(base + "/targets/" + aid, headers=h).status_code == 413
            assert api.post(base, json=plan(proof, key="oversized-plan"), headers=h).status_code == 413
            for key in ("actual-use", "oversized-observe"):
                assert api.post(base, json=note | {"key": key}, headers=h).status_code == 413
            assert opened == [] and durable() == saved
    finally:
        original.write_bytes(original_bytes)
    check("VERIFIED")
    assert api.get(base + "/targets/" + aid, headers=h).json() == proof
    assert api.post(base, json=note, headers=h).status_code == 200 and durable() == saved
    assert api.post(base, json={"kind": "WITHDRAW", "key": "w", "observation": "actual-use",
                               "reason": "Incorrect population"}, headers=h).status_code == 200
    board = api.get(base, headers=h).json()
    assert board["status"] == "UNKNOWN" and board["active_observation_count"] == 0
    assert board["ledger"][-2]["current"]["basis"] == "WITHDRAWN"


def test_owner_reports_estimates_and_plans_are_not_measurements(live, monkeypatch):
    from services.control_plane import outcome_observations as outcomes
    p, api, path, h = live
    base = path + "/outcomes"
    target = accepted(*live)
    assert api.post(base, json=plan(target), headers=h).status_code == 200
    for i, source in enumerate(("OWNER_REPORT", "OWNER_ESTIMATE")):
        note = {"kind": "OBSERVE", "key": str(i), "plan": "window-one", "observed_at": now().isoformat(),
                "source": source, "result": "Operator summary"}
        assert api.post(base, json=note, headers=h).status_code == 200
    data = api.get(base, headers=h).json()
    assert data["currently_supported_observation_count"] == 2 and data["current_measurement_source_count"] == 0
    assert [r["current"]["basis"] for r in data["ledger"]] == ["PLAN_ONLY", "OWNER_REPORT", "OWNER_ESTIMATE"]
    assert all(r["current"]["source_proof_status"] is None for r in data["ledger"])
    monkeypatch.setattr(outcomes, "MAX_PROOF_CHECKS", 0)
    limited = api.get(base, headers=h).json()
    assert limited["status"] == "OBSERVATIONS_UNVERIFIED" and limited["active_observation_count"] == 2
    assert all(r["current"]["accepted_proof_status"] == "UNVERIFIED" for r in limited["ledger"])
