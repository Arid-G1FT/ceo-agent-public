from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now

A = {"provider": "alpha", "model": "alpha-small"}
B = {"provider": "beta", "model": "beta-large"}
C = {"provider": "beta", "model": "beta-fast"}
UNLISTED = {"provider": "unknown", "model": "hidden"}
USAGE = {"status": "OBSERVED", "input_tokens": 50, "output_tokens": 20, "source_ref": "dsh:usage"}


def setup_routed_lab(lab):
    from services.control_plane import routing
    plan = {"routes": [A, B, C], "max_call_tokens": 1200}
    p = lab.project({"key": "one", "routing_policy": plan}, {"key": "two", "routing_policy": plan})
    a, b = lab.cap("a", "dsh", model=A["model"]), lab.cap("b", "dsh", model=B["model"])
    lab.claim(p.tasks["one"], a, status=403)
    routing.authorize(lab.db, p.id, [A, B, C], requests=8, tokens=5000, expires=now()+timedelta(hours=1), offline=True)
    lab.claim(p.tasks["one"], lab.cap("non-dsh"), status=403)
    return p, lab.claim(p.tasks["one"], a), lab.claim(p.tasks["two"], b)


def test_managed_recovery_requires_matching_reclamation_and_reconciled_calls(lab):
    from services.control_plane import host, routing
    p, a, b = setup_routed_lab(lab)
    aid = a["attempt_id"]
    reserve(lab, a, A, 1, "blocked")
    observation = dict(attempt_id=aid, session_id=a["identity"]["provider_session_id"], status="CLEANED",
                       termination="REVOKED", active=0, scratch_removed=True, kind="windows_job",
                       pid=121, job_id="job-test", members=[121], total=1)
    def recover(key="repair", **patch):
        return routing.recover_managed(lab.db, aid, key, {**observation, **patch})
    with pytest.raises(HTTPException):
        recover()
    host.cancel(aid, {})
    with pytest.raises(HTTPException):
        recover()
    routing.reconcile(lab.db, aid, "blocked", {**USAGE, "input_tokens": 0, "output_tokens": 0}, 0, "unsent")
    for wrong in [dict(attempt_id=b["attempt_id"]), dict(session_id="foreign"), dict(active=1),
                  dict(active=False), dict(scratch_removed=False), dict(termination="TIMEOUT"),
                  dict(kind="machine"), dict(status="UNAVAILABLE"), dict(pid=400), dict(members=[]),
                  dict(pid=1, members=[True]), dict(members=[121, 121]), dict(members=[121, -1]),
                  dict(total=0), dict(total=True), dict(members=[121, 122], total=1)]:
        with pytest.raises(HTTPException):
            recover(**wrong)
    assert lab.db.get("tasks", p.tasks["one"])["status"] == "CANCELLED"
    ticket = recover()
    assert recover() == ticket
    with pytest.raises(HTTPException):
        recover("conflict")
    next_agent = lab.cap("other", "dsh", model=A["model"])
    lab.claim(p.tasks["one"], next_agent, "wrong", 409)
    new = lab.claim(p.tasks["one"], next_agent, "repair")
    assert new == lab.claim(p.tasks["one"], next_agent, "repair")
    assert new["task_input"]["previous_attempt_id"] == aid and recover() == ticket
    assert lab.db.get("attempts", aid)["cleanup_status"] == "CLEANED"
    assert len(lab.db.get("tasks", p.tasks["one"])["attempt_ids"]) == 2
    lab.submit(a, status=409)
    assert reserve(lab, new, A, 1, "resumed")["dispatch"]


def test_managed_recovery_never_replays_a_different_supervisors_ticket(lab):
    from services.control_plane import routing
    _, order, _ = setup_routed_lab(lab)
    aid = order["attempt_id"]
    lab.db.update("host_work_orders", aid, {"recovery": {"key": "foreign", "previous_attempt_id": aid}})
    observation = dict(attempt_id=aid, session_id=order["identity"]["provider_session_id"], status="CLEANED",
                       termination="REVOKED", active=0, scratch_removed=True, kind="windows_job",
                       pid=121, job_id="job-test", members=[121], total=1)
    with pytest.raises(HTTPException) as refused:
        routing.recover_managed(lab.db, aid, "foreign", observation)
    assert refused.value.status_code == 409


def reserve(lab, order, route, step, call_id, status=None):
    return lab.command(order, "route-reserve", status, route=route, step=step, turn=1, call_id=call_id,
                       session_id=order["identity"]["provider_session_id"])


def settle(lab, order, call_id, route, status=None, usage=USAGE, **more):
    return lab.command(order, "route-settle", status, call_id=call_id, actual=route, usage=usage,
                       observation="DSH_ADAPTER", outcome="SUCCESS", **more)


def test_cross_provider_steps_pin_retries_and_account_actual_usage(lab):
    p, a, b = setup_routed_lab(lab)
    assert a["charter"]["rules"]["enforcement"]["budget"] == "KERNEL"
    with ThreadPoolExecutor(2) as pool:
        one, two = list(pool.map(lambda v: reserve(lab, *v), [(a, A, 1, "a1"), (b, B, 1, "b1")]))
    assert one["route"] == A and two["route"] == B and one["session_id"] != two["session_id"]
    assert one["status"] == "RESERVED" and one["reserved_tokens"] == 1200
    assert not reserve(lab, a, A, 1, "a1")["dispatch"]
    reserve(lab, a, C, 1, "a1", 409)
    lab.submit(a, status=409)
    first = settle(lab, a, "a1", A)
    assert first["billable_tokens"] == 70 and first["cost_status"] == "PENDING"
    assert first == settle(lab, a, "a1", A)
    settle(lab, a, "a1", C, 409)
    settle(lab, b, "b1", B)
    reserve(lab, a, C, 1, "wrong-retry", 409)
    reserve(lab, a, A, 1, "retry")
    settle(lab, a, "retry", A)
    reserve(lab, a, C, 2, "changed")
    settle(lab, a, "changed", C, 422, billed_micros=0, provider_receipt="test:zero")
    assert settle(lab, a, "changed", C)["cost_status"] == "PENDING"
    from services.control_plane.routing import reconcile
    reconcile(lab.db, a["attempt_id"], "changed", USAGE, 0, "test:zero")
    state = lab.command(a, "route-status")
    assert [r["route"] for r in state["calls"]] == [A, A, C]
    assert state["calls"][-1]["cost_status"] == "RECONCILED"
    assert state["session_id"] == one["session_id"]
    assert lab.command(b, "route-status")["calls"][0]["route"] == B
    assert lab.command(b, "route-status")["project_usage"]["tokens"] == 280
    result = lab.submit(a)
    assert result["usage"]["input_tokens"] == 150 and len(result["routing_receipts"]) == 3
    assert lab.db.get("attempts", a["attempt_id"])["reconciliation_status"] == "PENDING"
    reconcile(lab.db, a["attempt_id"], "a1", USAGE, 0, "test:usage:1")
    reconcile(lab.db, a["attempt_id"], "retry", USAGE, 0, "test:usage:2")
    assert lab.db.get("attempts", a["attempt_id"])["reconciliation_status"] == "RECONCILED"
    lab.review(result)


def test_denied_before_call_failure_no_implicit_fallback_and_unknown_stays_reserved(lab):
    p, a, _ = setup_routed_lab(lab)
    reserve(lab, a, UNLISTED, 1, "blocked", 403)
    lab.command(a, "route-reserve", 403, route=A, turn=1, step=1, call_id="spoof", session_id="session-b")
    assert not lab.command(a, "route-status")["calls"]
    assert any(e["event_type"] == "MODEL_ROUTE_DENIED" for e in lab.db.events(p.id)["items"])
    reserve(lab, a, A, 1, "first")
    failed = lab.command(a, "route-settle", call_id="first", outcome="FAILED", observation="UNAVAILABLE")
    assert failed["actual"] is None and failed["usage"] == {"status": "UNAVAILABLE"}
    assert failed["cost_status"] == "PENDING"
    assert lab.command(a, "route-status")["project_usage"] == {"tokens": 1200, "requests": 1}
    reserve(lab, a, B, 2, "over-budget", 409)
    lab.submit(a, status=409)
    from services.control_plane.routing import reconcile
    reconcile(lab.db, a["attempt_id"], "first", USAGE, 0, "verified provider invoice")
    reserve(lab, a, A, 1, "retry")
    mismatch = settle(lab, a, "retry", B)
    assert mismatch["status"] == "MISMATCH"
    reserve(lab, a, A, 2, "stop", 409)
    lab.submit(a, status=409)


def test_replacement_keeps_context_and_charges_across_attempts(lab):
    p, a, _ = setup_routed_lab(lab)
    reserve(lab, a, A, 1, "i")
    settle(lab, a, "i", A)
    lab.review(lab.submit(a, "broken"), verdict="CHANGES_REQUESTED")
    successor = lab.claim(a["task_id"], lab.cap("new", "dsh", model=C["model"]), key="replacement")
    assert successor["task_input"]["previous_attempt_id"] == a["attempt_id"]
    assert successor["task_input"]["title"] == a["task_input"]["title"]
    lab.post(f"/attempts/{a['attempt_id']}/cancel", {}, 409)
    assert lab.db.get("tasks", a["task_id"])["status"] == "IN_PROGRESS"
    assert lab.command(successor, "route-status")["node_usage"]["requests"] == 1
    reserve(lab, a, A, 1, "late", 409)
    reserve(lab, successor, C, 1, "new")
    settle(lab, successor, "new", C)
    from services.control_plane.routing import revoke
    revoke(lab.db, p.id)
    reserve(lab, successor, C, 2, "revoked", 403)
    lab.submit(successor, status=403)


def test_host_proof_is_scoped_to_identity_and_expires(lab):
    from services.control_plane import governance
    p = lab.project({"key": "t", "charter": {"require": ["native_network"]}})
    actor = lab.cap("a")
    with pytest.raises(HTTPException):
        governance.attest(lab.db, actor["capability_id"], {"native_network": "claimed"}, now(), "v1")
    governance.attest(lab.db, actor["capability_id"], {"native_network": "a" * 64},
                      now()+timedelta(minutes=1), "fixture/1")
    lab.claim(p.tasks["t"], lab.cap("other"), status=403)
    a = lab.claim(p.tasks["t"], actor)
    assert a["charter"]["rules"]["enforcement"]["native_network"] == "HOST"
    governance.withdraw(lab.db, actor["capability_id"])
    lab.claim(p.tasks["t"], actor, status=403)
    lab.command(a, "inbox", 403)
    lab.submit(a, status=403)


def test_managed_child_cannot_claim_non_routed_or_start_out_of_policy(lab):
    p = lab.project({"key": "normal"})
    actor = lab.cap("managed", "dsh", model=A["model"])
    lab.claim(p.tasks["normal"], actor, managed_route=A, status=403)
    assert not lab.db.list("attempts")
    q, a, _ = setup_routed_lab(lab)
    lab.claim(q.tasks["one"], lab.cap("a", "dsh", model=A["model"]), managed_route=UNLISTED, status=403)
    assert len(lab.db.list("attempts")) == 2


def test_only_trusted_runtime_can_record_calls_and_no_rebind(lab):
    _, a, _ = setup_routed_lab(lab)
    endpoint = f"/api/v2/host/attempts/{a['attempt_id']}/route-reserve"
    data = {**lab.lease(a), "session_id": a["identity"]["provider_session_id"],
            "call_id": "from-model", "route": A, "turn": 1, "step": 1}
    assert lab.client.post(endpoint, json=data).status_code == 403
    from services.control_plane.routing import authorize
    q = lab.project({"key": "extra", "routing_policy": {"routes": [A], "max_call_tokens": 100}})
    authorize(lab.db, q.id, [A], requests=3, tokens=1000, expires=now()+timedelta(minutes=5), offline=True)
    lab.claim(q.tasks["extra"], lab.cap("a", "dsh", model=A["model"]), managed_route=A, status=409)


def test_reattaching_a_child_cannot_change_its_initial_provider(lab):
    from services.control_plane.routing import authorize
    other = {"provider": "elsewhere", "model": A["model"]}
    routes = [A, other]
    p = lab.project({"key": "t", "routing_policy": {"routes": routes, "max_call_tokens": 100}})
    authorize(lab.db, p.id, routes, requests=3, tokens=1000, expires=now()+timedelta(minutes=5), offline=True)
    actor = lab.cap("child", "dsh", model=A["model"])
    a = lab.claim(p.tasks["t"], actor, managed_route=A)
    lab.claim(p.tasks["t"], actor, managed_route=other, status=409)
    reserve(lab, a, other, 1, "swapped", 403)
    assert reserve(lab, a, A, 1, "initial")["dispatch"]


def test_wrong_adapter_mode_refused_before_claim_and_heartbeat_cannot_settle(lab):
    from services.control_plane.routing import authorize
    p = lab.project({"key": "t", "routing_policy": {"routes": [A], "max_call_tokens": 100}})
    authorize(lab.db, p.id, [A], requests=3, tokens=1000, expires=now()+timedelta(minutes=5), offline=True)
    actor = lab.cap("child", "dsh", model=A["model"])
    lab.claim(p.tasks["t"], actor, managed_route=A, adapter_mode="METERED", status=403)
    assert not lab.db.list("attempts") and lab.db.get("tasks", p.tasks["t"])["status"] == "READY"
    a = lab.claim(p.tasks["t"], actor, managed_route=A, adapter_mode="OFFLINE")
    reserve(lab, a, A, 1, "a")
    settle(lab, a, "a", A)
    lab.command(a, "heartbeat", source_ref="runtime")
    assert lab.db.get("attempts", a["attempt_id"])["reconciliation_status"] == "PENDING"
