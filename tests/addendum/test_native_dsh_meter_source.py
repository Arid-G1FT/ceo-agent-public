"""Private SQLite + in-process reference driver. No DSH installation, bill, or real grants."""
from copy import deepcopy
from types import MappingProxyType, SimpleNamespace

import pytest
from fastapi import HTTPException

from services.control_plane import native_admission as admission
from services.control_plane import native_execution as execute, native_receipt as receipt
from services.control_plane import native_turn_recovery as recovery
from services.control_plane.codex_session import Reply, TurnFailure
from services.control_plane.host_common import emit, fingerprint
from services.control_plane.native_late_receipt import LateTerminal
from services.control_plane.planning.contracts import ImportedUsage
from services.control_plane.store import Store


@pytest.fixture
def lab_turn(tmp_path, monkeypatch):
    # Mimic a service-installed driver's identity, not verification of the real DSH transport.
    driver = SimpleNamespace(harness="dsh")
    monkeypatch.setattr(admission, "_DRIVERS", MappingProxyType({"codex": admission.CODEX, "dsh": driver}))
    db = Store(tmp_path / "meter.sqlite")
    identity = dict(harness="dsh", provider_session_id="session-a", agent_id="worker")
    actor = fingerprint(identity)
    team = SimpleNamespace(pid="project", actors=[actor], seat_verifier=driver)
    db.insert("host_capabilities", dict(capability_id=actor, declaration=dict(identity=identity)))
    dispatch = dict(task="task", approval="approval")
    ticket = dict(key="request", actor=actor, task="task", attempt="attempt", dispatch=dispatch, status="RESERVED",
                  reserved=300)
    stamp = admission.source_stamp(driver)
    db.insert("planning_cases", dict(authorization="grant", project_id="project", stage="ACTIVE",
              approval="decision", calls=[], engineering=dict(succession=stamp, receipt=dict(digest="approval"),
                                                              execution=[ticket])))
    emit(db, "project", "PLANNING_APPROVED", dict(authorization="grant", receipt="approval", decision="decision"))
    emit(db, "project", "WORKBENCH_UPDATED", dict(authorization="grant", operation="reserve",
                                                  key=ticket["key"], receipt=fingerprint(ticket)))
    return db, team, ticket


def reply(*, obs=True, source="dsh", sid="session-a", turn="message-a"):
    # Deliberately independent of the production ref-construction helper.
    usage = dict(ref=f"{source}:{turn}")
    if obs:
        usage.update(status="OBSERVED", input_tokens=17, output_tokens=9, source_ref=f"{source}:{sid}:{turn}")
    return Reply(turn, {"action": "submit"}, ImportedUsage(**usage))


def record(lab, result=None, **overrides):
    db, team, ticket = lab
    kwargs = dict(seat="session-a", driver=team.seat_verifier)
    kwargs.update(overrides)
    return recovery.record_terminal(db, "project", "grant", ticket, result or reply(), **kwargs)


def settle(lab, result):
    db, team, ticket = lab
    state = db.get("planning_cases", "project")
    return execute.settle(db, state, team, ticket["actor"], None, None, "session-a", {}, ticket, result)


def test_original_receipt_keeps_tokens_not_a_fictional_invoice(lab_turn):
    db, team, ticket = lab_turn
    stamp = record(lab_turn)
    assert record(lab_turn) == stamp
    row, = Store(db.path).list(recovery.TABLE)
    proof = row["record"]
    assert proof["seat_source_v1"] == "dsh" and proof["external_billed_micros"] is None
    assert proof["external_cost_status"] == "PENDING"
    assert proof["usage"] == dict(status="OBSERVED", input_tokens=17, output_tokens=9)
    state = db.get("planning_cases", "project")
    used, charged = recovery._observed_once(state, ticket, proof, "session-a")
    assert charged == 26 and used["ref"] == "dsh:message-a" and used["source_ref"] == "dsh:session-a:message-a"
    assert used["cash_micros"] == 0  # Internal debit only.
    assert recovery.inspect_request(db, "project", "grant", "request")["effect"] == "UNVERIFIED"
    assert state["engineering"]["execution"] == [ticket] and not db.list("host_results")


@pytest.mark.parametrize("kind", ["old-default", "caller-label", "other-singleton", "foreign-seat", "foreign-source",
                                  "foreign-grant-stamp", "foreign-attempt", "late-codex", "dot-return"])
def test_unbound_or_legacy_observations_do_not_become_dsh_terminals(lab_turn, kind):
    db, team, ticket = lab_turn
    kw, r = {}, reply()
    if kind == "old-default":
        kw["driver"] = admission.CODEX
    elif kind == "caller-label":
        kw["driver"] = "dsh"
    elif kind == "other-singleton":
        kw["driver"] = SimpleNamespace(harness="dsh")
    elif kind == "foreign-seat":
        r = reply(sid="other-session")
    elif kind == "foreign-source":
        r = reply(source="codex")
    elif kind == "foreign-grant-stamp":
        state = db.get("planning_cases", "project")
        state["engineering"]["succession"] = {}
        db.put("planning_cases", state, expected_version=state["version"])
    elif kind == "foreign-attempt":
        ticket["attempt"] = "another-attempt"   # Not the stored booking.
    elif kind == "late-codex":
        r = LateTerminal(r.turn, "submit", fingerprint(r.answer), r.usage)
    else:
        raw = r.usage.model_dump()
        raw["from_dot"] = dict(name="dot", request_ref="req", ticket="ticket", kind="TRIAGE")
        r = Reply(r.turn, r.answer, ImportedUsage(**raw))
    with pytest.raises(HTTPException):
        record(lab_turn, r, **kw)
    assert not db.list(recovery.TABLE) and not db.list("host_results")


@pytest.mark.parametrize("kind", ["other-session", "other-attempt", "other-provider", "missing-stamp", "other-booking"])
def test_recovery_cannot_reassign_original_usage(lab_turn, kind):
    db, _, ticket = lab_turn
    record(lab_turn)
    proof = db.list(recovery.TABLE)[0]["record"]
    sid = "session-b" if kind == "other-session" else "session-a"
    if kind == "other-attempt":
        ticket = dict(ticket, attempt="attempt-b")
    elif kind == "other-booking":
        ticket = dict(ticket, key="another")
    elif kind == "other-provider":
        proof["provider_ref"] = fingerprint(["project", "codex:message-a"])
    elif kind == "missing-stamp":
        del proof["seat_source_v1"]
    with pytest.raises(HTTPException):
        recovery._observed_once(db.get("planning_cases", "project"), ticket, proof, sid)


def test_settlement_missing_usage_keeps_reservation_and_performs_no_action(lab_turn):
    db, _, ticket = lab_turn
    result = settle(lab_turn, reply(obs=False))
    assert result["status"] == "RESERVED" and result["reason"] == "METER_UNKNOWN"
    report = recovery.inspect_request(db, "project", "grant", "request")
    assert report["model"] == "RETURNED" and report["usage"]["status"] == "UNAVAILABLE"
    assert db.get("planning_cases", "project")["engineering"]["execution"] == [ticket]
    assert not db.list("host_results") and not db.list("attempts")


def test_failed_observed_turn_records_exact_usage_and_no_host_action(lab_turn):
    db, _, _ = lab_turn
    result = settle(lab_turn, TurnFailure(reply().usage))
    assert (result["charged"], result["status"], result["external_billed_micros"]) == (26, "REJECTED", None)
    entry = db.get("planning_cases", "project")["engineering"]["execution"][0]
    closed = {"receipt": fingerprint(entry)}
    receipt._channel(db, "project", entry, closed, False)
    assert result["external_cost_status"] == "PENDING"
    for field in ("seat_source_v1", "external_billed_micros", "external_cost_status"):
        historic = deepcopy(entry)
        del historic[field]
        with pytest.raises(HTTPException):
            receipt._channel(db, "project", historic, {"receipt": fingerprint(historic)}, False)
    # Unsealed history fallback is exclusive to actual old Codex records.
    with pytest.raises(HTTPException):
        receipt._channel(db, "project", entry, {}, True)
    assert not db.list("attempts") and not db.list("host_results")


@pytest.mark.parametrize("source,session", [("codex", "session-a"), ("dsh", "session-b")])
def test_wrong_source_does_not_charge_even_if_broker_reports_a_count(lab_turn, source, session):
    db, _, ticket = lab_turn
    with pytest.raises(HTTPException):
        settle(lab_turn, reply(source=source, sid=session))
    assert not db.list(recovery.TABLE)
    assert db.get("planning_cases", "project")["engineering"]["execution"] == [ticket]
