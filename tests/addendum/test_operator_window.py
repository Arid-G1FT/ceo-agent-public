"""Only signed-off, isolated operator windows may use separately funded provider routes."""
from datetime import timedelta

from fastapi import HTTPException
import pytest

from adapters.executors.native import bridge
from packages.contracts.schemas import now
from services.control_plane import meter, routing


OPEN = {"provider": "openai", "model": "o1"}
A = {"provider": "anthropic", "model": "a1"}
G = {"provider": "google", "model": "g1"}
USAGE = {"status": "OBSERVED", "input_tokens": 11, "output_tokens": 3, "source_ref": "probe:1"}
CLEAN = {"status": "CLEANED", "active": 0, "scratch_removed": True}


def allow(db, pid, **changes):
    config = dict(routes=[OPEN, A, G], expires=now()+timedelta(hours=1), requests=5, tokens=4000,
                  max_tokens=800, evidence_sha256="7"*64, prepaid_limit_micros=20_000_000,
                  prior={"requests": 76, "tokens": 93372, "held": 0, "books_sha256": "9"*64})
    return meter.open_window(db, pid, **{**config, **changes})


def claim(lab, p, k, name="claude-code", model="a1"):
    return bridge.claim(p.tasks[k], name, "version1", model, k)


def native(key):
    return {"key": key, "charter": {"network": "host_policy"}}


@pytest.mark.parametrize("native_first", [True, False])
def test_one_responsibility_cannot_spend_twice_across_entrypoints(lab, native_first):
    from services.control_plane import governance
    p = lab.project({"key": "routed", "routing_policy": {"routes": [G], "max_call_tokens": 800}})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [G], requests=5, tokens=4000, expires=now()+timedelta(minutes=5), meter=proof)
    b = lab.claim(p.tasks["routed"], lab.cap("b", "dsh", model="g1"))
    extra = lab.post(f"/api/v1/projects/{p.id}/tasks", {"title": "native", "description": "text",
                     "status": "READY", "node_id": b["node_id"]})
    governance.amend(lab.db, extra["task_id"], 1, governance.Charter(network="host_policy"))
    a = bridge.claim(extra["task_id"], "claude-code", "cli", "a1", "separate")
    assert a["responsibility"]["budget_limit"]["tokens"] == 2000
    usage = {**USAGE, "input_tokens": 747}

    def take_routed(key, status=200):
        return lab.command(b, "route-reserve", status, session_id=b["identity"]["provider_session_id"],
                           call_id=key, route=G, step=1, turn=1)

    for key in ("1", "2"):
        if native_first:
            job = bridge.prepare(lab.db, a, key, approved=True, meter=proof)
            bridge.finish(lab.db, a, job["run_id"], dict(text="text", native_session_id=key,
                          native_run_ref=None, usage=usage, receipt_sha256="a" * 64), CLEAN)
        else:
            take_routed(key)
            lab.command(b, "route-settle", call_id=key, outcome="SUCCESS", observation="DSH_ADAPTER",
                        actual=G, usage=usage)
    if native_first:
        take_routed("3", 409)
    else:
        with pytest.raises(HTTPException) as denied:
            bridge.prepare(lab.db, a, "3", approved=True, meter=proof)
        assert denied.value.status_code == 409
    assert len(meter.charges(lab.db, lab.db.get("settings", meter._WINDOW))) == 2


def test_operator_close_invalidates_live_native_effects_but_preserves_observations(lab):
    import json
    p = lab.project(native("a"))
    proof = allow(lab.db, p.id)
    a = claim(lab, p, "a")
    run = bridge.prepare(lab.db, a, "1", approved=True, meter=proof)["run_id"]
    assert bridge.is_live(a, run)
    meter.close_window(lab.db, proof)
    dispatchable = bridge.is_live(a, run)
    text = json.dumps(dict(action="submit", name="late.txt", content="late", evidence="test"))
    row = bridge.finish(lab.db, a, run, dict(text=text, native_session_id="a", native_run_ref=None,
                        usage=USAGE, receipt_sha256="a"*64), CLEAN)
    assert row["cleanup"] == CLEAN and row["tokens"] == 14
    with pytest.raises(HTTPException) as closed:
        bridge.apply_reply(a, run)
    assert closed.value.status_code == 403 and not dispatchable
    assert "native_submission_hash" not in lab.db.get("host_work_orders", a["attempt_id"])
    assert not lab.db.list("artifacts")


def test_operator_close_invalidates_managed_writes_after_settlement(lab):
    p = lab.project({"key": "b", "routing_policy": {"routes": [G], "max_call_tokens": 800}})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [G], requests=5, tokens=4000, expires=now()+timedelta(minutes=2), meter=proof)
    b = lab.claim(p.tasks["b"], lab.cap("b", "dsh", model="g1"))
    lab.command(b, "route-reserve", session_id=b["identity"]["provider_session_id"], call_id="x", route=G,
                step=1, turn=1)
    lab.command(b, "route-settle", call_id="x", outcome="SUCCESS", observation="DSH_ADAPTER", actual=G, usage=USAGE)
    meter.close_window(lab.db, proof)
    lab.submit(b, status=403)
    assert not lab.db.list("artifacts")
    assert lab.db.get("host_work_orders", b["attempt_id"])["calls"][0]["billable_tokens"] == 14


@pytest.mark.parametrize("stop", ["window", "route"])
def test_closed_authority_can_only_record_a_bound_inflight_observation(lab, stop):
    p = lab.project({"key": "b", "routing_policy": {"routes": [G], "max_call_tokens": 800}})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [G], requests=5, tokens=4000, expires=now()+timedelta(minutes=2), meter=proof)
    b = lab.claim(p.tasks["b"], lab.cap("b", "dsh", model="g1"))
    admission = dict(session_id=b["identity"]["provider_session_id"], call_id="x", route=G, step=1, turn=1)
    lab.command(b, "route-reserve", **admission)
    if stop == "window":
        meter.close_window(lab.db, proof)
    else:
        routing.revoke(lab.db, p.id)
    report = dict(call_id="x", outcome="SUCCESS", observation="PROVIDER", actual=G, usage=USAGE)
    lab.command(b, "route-reserve", 403, **admission)
    lab.command(b, "route-settle", 409, **report, fencing_token="other")
    missing = lab.client.post(f"/api/v2/host/attempts/{b['attempt_id']}/route-settle",
                              json={**lab.lease(b), **report})
    assert missing.status_code == 403
    row = lab.command(b, "route-settle", **report)
    assert row["status"] == "UNVERIFIED" and row["billable_tokens"] == 14
    assert row == lab.command(b, "route-settle", **report)
    lab.command(b, "route-settle", 409, **{**report, "usage": {**USAGE, "output_tokens": 4}})
    lab.submit(b, status=403)
    assert not lab.db.list("artifacts")
    charges = meter.charges(lab.db, lab.db.get("settings", meter._WINDOW))
    assert charges == [row] and row["cost_status"] == "PENDING"


@pytest.mark.parametrize("late_invoice", [False, True])
def test_closed_window_returns_only_the_original_submission_receipt(lab, late_invoice):
    p = lab.project(native("a"))
    proof = allow(lab.db, p.id)
    a = claim(lab, p, "a")
    run = bridge.prepare(lab.db, a, "1", approved=True, meter=proof)["run_id"]
    text = '{"action":"submit","name":"file.txt","content":"fixed","evidence":"test"}'
    bridge.finish(lab.db, a, run, dict(text=text, native_session_id="a", native_run_ref=None,
                  usage={"status": "UNAVAILABLE"} if late_invoice else USAGE, receipt_sha256="a"*64), CLEAN)
    result = bridge.apply_reply(a, run)
    meter.close_window(lab.db, proof)
    if late_invoice:
        assert result["usage"]["status"] == "UNAVAILABLE"
        bridge.reconcile(lab.db, a["attempt_id"], run, USAGE, 10, "invoice:later")
    with pytest.raises(HTTPException) as stale:
        bridge.apply_reply({**a, "fencing_token": "other"}, run)
    assert stale.value.status_code == 409
    assert bridge.apply_reply(a, run) == result
    saved, = lab.db.list("host_results")
    lab.post("/results", {**saved["result"], "idempotency_key": "changed"}, 403)
    lab.post("/results", {**saved["result"], "summary": "changed"}, 409)
    lab.post("/results", {**saved["result"], "fencing_token": "other"}, 409)
    assert len(lab.db.list("artifacts")) == len(lab.db.list("host_results")) == 1


def test_missing_native_usage_holds_shared_pool_even_with_a_text_reply(lab):
    p = lab.project(native("a"), native("b"))
    proof = allow(lab.db, p.id)
    a = claim(lab, p, "a")
    b = claim(lab, p, "b", "antigravity", "g1")
    run = bridge.prepare(lab.db, a, "first", approved=True, meter=proof)["run_id"]
    bridge.finish(lab.db, a, run, dict(text="observed", native_session_id="first", native_run_ref=None,
                  usage={"status": "UNAVAILABLE"}, receipt_sha256="a"*64), CLEAN)
    with pytest.raises(HTTPException) as held:
        bridge.prepare(lab.db, b, "next", approved=True, meter=proof)
    assert held.value.status_code == 429
    bridge.reconcile(lab.db, a["attempt_id"], run, USAGE, 21, "invoice:1")
    assert bridge.prepare(lab.db, b, "next", approved=True, meter=proof)["budget_receipt"]


def test_managed_missing_usage_holds_shared_pool_until_reconciled(lab):
    p = lab.project(native("a"), {"key": "b", "routing_policy": {"routes": [G], "max_call_tokens": 800}})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [G], requests=5, tokens=4000, expires=now()+timedelta(minutes=2), meter=proof)
    a = claim(lab, p, "a")
    b = lab.claim(p.tasks["b"], lab.cap("b", "dsh", model="g1"))
    lab.command(b, "route-reserve", session_id=b["identity"]["provider_session_id"], call_id="x", route=G,
                step=1, turn=1)
    lab.command(b, "route-settle", call_id="x", outcome="ABORTED", observation="UNAVAILABLE")
    with pytest.raises(HTTPException) as held:
        bridge.prepare(lab.db, a, "retry", approved=True, meter=proof)
    assert held.value.status_code == 429
    routing.reconcile(lab.db, b["attempt_id"], "x", USAGE, 12, "invoice:1")
    assert bridge.prepare(lab.db, a, "retry", approved=True, meter=proof)["budget_receipt"]


def test_operator_model_change_preserves_limits_history_and_outstanding_cash(lab):
    p = lab.project(native("a"), native("b"), native("c"))
    proof = allow(lab.db, p.id, requests=2)
    a = claim(lab, p, "a")
    b = claim(lab, p, "b", model="a2")
    c = claim(lab, p, "c", model="a2")
    def change(pid=p.id, old=A, new="a2", evidence="8"*64, grant=proof):
        return meter.replace_model(lab.db, pid, grant, old, new, evidence_sha256=evidence)
    def run(order, grant):
        return bridge.prepare(lab.db, order, order["task_id"] + grant["evidence_sha256"], approved=True, meter=grant)
    for bad in (dict(pid="elsewhere"), dict(old={"provider": "anthropic", "model": "absent"}),
                dict(evidence="bad"), dict(evidence=proof["evidence_sha256"]), dict(new=" ")):
        with pytest.raises(HTTPException):
            change(**bad)
    with pytest.raises(HTTPException):
        run(b, proof)
    original = meter.window(lab.db, p.id, proof, [A])
    job = run(a, proof)
    with pytest.raises(HTTPException):
        change()
    bridge.finish(lab.db, a, job["run_id"], None, CLEAN)
    bridge.reconcile(lab.db, a["attempt_id"], job["run_id"], USAGE, 2100, "invoice:1")
    updated = change()
    new_route = {**A, "model": "a2"}
    grant = meter.window(lab.db, p.id, updated, [new_route, OPEN, G])
    digest = meter.host.fingerprint({"before": A, "after": new_route, "prior_proof": proof, "approval_sha256": "8"*64})
    assert updated == {**proof, "evidence_sha256": digest}
    assert grant == {**original, "proof": updated, "routes": [OPEN, new_route, G]}
    assert meter.balance(grant, meter.charges(lab.db, grant)) == 20_000_000 - 2100
    for invalid in (lambda: change(), lambda: meter.window(lab.db, p.id, updated, [A]),
                    lambda: run(b, proof), lambda: run(a, updated)):
        with pytest.raises(HTTPException):
            invalid()
    second = run(b, updated)
    assert second["requested_model"] == "a2"
    bridge.finish(lab.db, b, second["run_id"], None, CLEAN)
    bridge.reconcile(lab.db, b["attempt_id"], second["run_id"], USAGE, 2300, "invoice:2")
    with pytest.raises(HTTPException) as exhausted:
        run(c, updated)
    assert exhausted.value.status_code == 429
    meter.close_window(lab.db, updated)
    with pytest.raises(HTTPException):
        change(grant=updated, old=new_route, new="a3", evidence="4"*64)


@pytest.mark.parametrize("action", ["rotate", "reuse_pool", "serial_dsh"])
def test_paid_receipt_does_not_confirm_native_cleanup(lab, action):
    policy = {"routes": [OPEN], "max_call_tokens": 800}
    p = lab.project(native("a"), native("g"), {"key": "dsh", "routing_policy": policy})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [OPEN], requests=5, tokens=4000, expires=now()+timedelta(minutes=2),
                      meter=proof, parallel=False)
    worker = claim(lab, p, "a")
    job = bridge.prepare(lab.db, worker, "unconfirmed", approved=True, meter=proof)
    pending = {"status": "UNAVAILABLE", "active": None, "scratch_removed": False}
    bridge.finish(lab.db, worker, job["run_id"], None, pending)
    bridge.reconcile(lab.db, worker["attempt_id"], job["run_id"], USAGE, 2100, "invoice:paid")
    assert lab.db.get("host_work_orders", worker["attempt_id"])["native_active"]
    if action == "rotate":
        with pytest.raises(HTTPException) as denied:
            meter.replace_model(lab.db, p.id, proof, A, "a2", evidence_sha256="8"*64)
        assert denied.value.status_code == 409
    elif action == "reuse_pool":
        other = claim(lab, p, "g", "antigravity", "g1")
        with pytest.raises(HTTPException) as denied:
            bridge.prepare(lab.db, other, "same-pool", approved=True, meter=proof)
        assert denied.value.status_code == 429
    else:
        child = lab.claim(p.tasks["dsh"], lab.cap("dsh", "dsh", model="o1"))
        lab.command(child, "route-reserve", 429, session_id=child["identity"]["provider_session_id"],
                    call_id="second", route=OPEN, step=1, turn=1)
    grant = meter.window(lab.db, p.id, proof, [A])
    items = meter.charges(lab.db, grant)
    assert len(items) == 1 and meter.balance(grant, items) == 20_000_000 - 2100


def test_separate_explicit_operator_window_is_required(lab):
    p = lab.project(native("x"))
    o = claim(lab, p, "x")
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, o, "paid", approved=True,
                       meter={"cash_limit_cny": 20, "max_tokens": 800, "evidence_sha256": "8"*64, "single_request": True})
    with pytest.raises(HTTPException):
        allow(lab.db, p.id, prior={"requests": 0, "tokens": 0, "held": 7, "books_sha256": "9"*64})
    proof = allow(lab.db, p.id)
    for changes in ({"max_tokens": 810}, {"evidence_sha256": "a"*64}, {"single_request": False}):
        with pytest.raises(HTTPException):
            bridge.prepare(lab.db, o, "tamper", approved=True, meter={**proof, **changes})
    q = lab.project(native("y"))
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, claim(lab, q, "y"), "other", approved=True, meter=proof)
    with pytest.raises(HTTPException):
        allow(lab.db, q.id)
    meter.close_window(lab.db, proof)
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, o, "revoked", approved=True, meter=proof)
    assert not lab.db.get("host_work_orders", o["attempt_id"]).get("native_runs")


def test_operator_cannot_restore_stale_authority_by_switching_back(lab):
    p = lab.project(native("a"))
    initial = allow(lab.db, p.id)
    middle = meter.replace_model(lab.db, p.id, initial, A, "a2", evidence_sha256="8"*64)
    meter.replace_model(lab.db, p.id, middle, {**A, "model": "a2"}, A["model"],
                        evidence_sha256=initial["evidence_sha256"])
    with pytest.raises(HTTPException):
        meter.window(lab.db, p.id, initial, [A])


def test_native_and_managed_share_one_prepaid_hold_keep_other_routes_separate(lab):
    policy = {"routes": [G, OPEN], "max_call_tokens": 800}
    p = lab.project(native("a"), {"key": "b", "routing_policy": policy}, {"key": "c", "routing_policy": policy})
    proof = allow(lab.db, p.id, requests=3)
    routing.authorize(lab.db, p.id, [G, OPEN], requests=5, tokens=4000, expires=now()+timedelta(minutes=2),
                      meter=proof, parallel=True)
    a = claim(lab, p, "a")
    b, c = [lab.claim(p.tasks[k], lab.cap(k, "dsh", model=model)) for k, model in [("b", "g1"), ("c", "o1")]]

    def take(o, route, key, code=200):
        return lab.command(o, "route-reserve", code, session_id=o["identity"]["provider_session_id"],
                           call_id=key, route=route, step=1, turn=1)

    job = bridge.prepare(lab.db, a, "real", approved=True, meter=proof)
    assert job["funding"] == "PREPAID_CNY" and job["budget_receipt"]
    take(b, G, "shared", 429)
    before = take(c, OPEN, "direct")
    assert before["funding"] == "DIRECT_USD" and not take(c, OPEN, "direct")["dispatch"]
    bridge.finish(lab.db, a, job["run_id"], None, CLEAN)
    take(b, G, "shared", 429)
    with pytest.raises(HTTPException):
        bridge.reconcile(lab.db, a["attempt_id"], job["run_id"], USAGE, 20_000_001, "invoice:1")
    bridge.reconcile(lab.db, a["attempt_id"], job["run_id"], USAGE, 2100, "invoice:1")
    current = take(b, G, "shared")
    assert current["funding"] == "PREPAID_CNY" and current["budget_receipt"] != job["budget_receipt"]
    row = lab.command(b, "route-settle", call_id="shared", actual=G, outcome="SUCCESS",
                      usage=USAGE, observation="PROVIDER")
    assert row["cost_status"] == "PENDING"
    with pytest.raises(HTTPException):
        routing.reconcile(lab.db, b["attempt_id"], "shared", USAGE, 12, "invoice:1")
    with pytest.raises(HTTPException):
        routing.reconcile(lab.db, b["attempt_id"], "shared", USAGE, 12, "invoice:1 ")
    routing.reconcile(lab.db, b["attempt_id"], "shared", USAGE, 2300, "invoice:2")
    take(b, G, "over", 429)


@pytest.mark.parametrize("first,second", [(G, OPEN), (OPEN, G)])
def test_disallow_cross_funding_overlap_without_parallel_permission(lab, first, second):
    policy = {"routes": [G, OPEN], "max_call_tokens": 800}
    p = lab.project({"key": "a", "routing_policy": policy}, {"key": "b", "routing_policy": policy})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [G, OPEN], requests=5, tokens=4000, expires=now()+timedelta(minutes=2),
                      meter=proof, parallel=False)
    for key, route, code in [("a", first, 200), ("b", second, 429)]:
        o = lab.claim(p.tasks[key], lab.cap(key, "dsh", model=route["model"]))
        lab.command(o, "route-reserve", code, session_id=o["identity"]["provider_session_id"],
                    call_id=key, route=route, step=1, turn=1)


@pytest.mark.parametrize("native_first", [True, False])
def test_serial_dsh_cannot_overlap_an_unrelated_native_reservation(lab, native_first):
    policy = {"routes": [OPEN], "max_call_tokens": 800}
    p = lab.project(native("worker"), {"key": "dsh", "routing_policy": policy})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [OPEN], requests=5, tokens=4000, expires=now()+timedelta(minutes=2),
                      meter=proof, parallel=False)
    worker = claim(lab, p, "worker")
    child = lab.claim(p.tasks["dsh"], lab.cap("dsh", "dsh", model="o1"))
    if native_first:
        bridge.prepare(lab.db, worker, "first", approved=True, meter=proof)
    lab.command(child, "route-reserve", 429 if native_first else 200,
                session_id=child["identity"]["provider_session_id"], call_id="dsh", route=OPEN, step=1, turn=1)
    if not native_first:
        with pytest.raises(HTTPException) as refused:
            bridge.prepare(lab.db, worker, "second", approved=True, meter=proof)
        assert refused.value.status_code == 429
    assert len(meter.charges(lab.db, meter.window(lab.db, p.id, proof, [OPEN]))) == 1


def test_frozen_call_bound_cannot_exceed_meter(lab):
    policy = {"routes": [G], "max_call_tokens": 900}
    p = lab.project({"key": "a", "routing_policy": policy})
    proof = allow(lab.db, p.id)
    routing.authorize(lab.db, p.id, [G], requests=3, tokens=4000, expires=now()+timedelta(minutes=3), meter=proof)
    o = lab.claim(p.tasks["a"], lab.cap("a", "dsh", model="g1"))
    assert o["task_input"]["routing_policy"]["max_call_tokens"] == 800
    held = lab.command(o, "route-reserve", session_id=o["identity"]["provider_session_id"],
                       call_id="one", route=G, step=1, turn=1)
    assert held["reserved_tokens"] == 800


def test_wrong_model_expiry_and_direct_native_default_denied(lab):
    p = lab.project(native("a"), native("b"))
    bad = claim(lab, p, "a", "codex", "a1")
    with pytest.raises(HTTPException):
        allow(lab.db, p.id, expires=now()-timedelta(seconds=5))
    proof = allow(lab.db, p.id)
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, bad, "bad", approved=True, meter=proof)
    with pytest.raises(HTTPException):
        routing.authorize(lab.db, p.id, [{"provider": "other", "model": "o1"}], requests=1, tokens=800,
                          expires=now()+timedelta(minutes=2), meter=proof)
    # Paid windows are available only to the isolated metered supervisor, never raw-key execute().
    with pytest.raises(HTTPException):
        import sys
        bridge.execute(claim(lab, p, "b", "codex", "o1"), sys.executable, "no-gateway", approved=True, meter=proof)


def test_record_rejected_response_usage_without_releasing_or_storing_its_body(lab):
    p = lab.project(native("a"))
    proof = allow(lab.db, p.id)
    o = claim(lab, p, "a")
    aid = o["attempt_id"]
    job = bridge.prepare(lab.db, o, "invalid", approved=True, meter=proof)
    bad = dict(text="bad host output", native_session_id="", native_run_ref="invalid", usage=USAGE)
    assert bridge.finish(lab.db, o, job["run_id"], bad, CLEAN)["status"] == "INVALID_RECEIPT"
    data = dict(reservation=job["budget_receipt"], usage=USAGE, response_sha256="a"*64, model="a1")
    with pytest.raises(HTTPException):
        bridge.record_partial(lab.db, aid, job["run_id"], **data, finish_reason="max_tokens")
    row = bridge.record_partial(lab.db, aid, job["run_id"], **data, finish_reason="invalid_receipt")
    assert row["tokens"] == 14 and row["cost_status"] == "PENDING" and row["status"] == "REJECTED"
    assert "bad host output" not in str(lab.db.get("host_work_orders", aid))
    with pytest.raises(HTTPException):
        bridge.apply_reply(o, job["run_id"])
    assert bridge.prepare(lab.db, o, "new", approved=True, meter=proof)["budget_receipt"] != data["reservation"]


@pytest.mark.parametrize("reason", ["host_decode_error", "late_unverified"])
def test_host_decode_failure_requires_bound_usage_and_never_delivers_a_replay(lab, reason):
    p = lab.project(native("a"))
    proof = allow(lab.db, p.id)
    order = claim(lab, p, "a", "antigravity", "g1")
    aid = order["attempt_id"]
    job = bridge.prepare(lab.db, order, "parse", approved=True, meter=proof)
    digest = "c" * 64
    evidence = dict(reservation=job["budget_receipt"], model="g1", response_sha256=digest,
                    usage={**USAGE, "source_ref": "provider:" + digest}, finish_reason=reason)

    def record(**changes):
        return bridge.record_partial(lab.db, aid, job["run_id"], **{**evidence, **changes})

    with pytest.raises(HTTPException):
        record()
    assert bridge.finish(lab.db, order, job["run_id"], None, CLEAN)["status"] == "NO_RECEIPT"
    for changes in ({"model": "a1"}, {"reservation": "other"}, {"usage": USAGE},
                    {"response_sha256": "d" * 64}, {"usage": {"status": "UNAVAILABLE"}}):
        with pytest.raises(HTTPException):
            record(**changes)
    with pytest.raises(HTTPException) as held:
        bridge.prepare(lab.db, order, "still-held", approved=True, meter=proof)
    assert held.value.status_code == 429
    row = record()
    assert row["status"] == "REJECTED" and row["tokens"] == 14 and row["cost_status"] == "PENDING"
    assert record() == row
    with pytest.raises(HTTPException):
        record(usage={**evidence["usage"], "input_tokens": 12})
    with pytest.raises(HTTPException):
        bridge.apply_reply(order, job["run_id"])
    assert not lab.db.list("artifacts")
    grant = lab.db.get("settings", meter._WINDOW)
    assert meter.charges(lab.db, grant) == [row]
    assert grant["cash_reserved_micros"] == 20_000_000
    assert lab.db.get("attempts", aid)["reconciliation_status"] == "PENDING"
    again = bridge.prepare(lab.db, order, "retry", approved=True, meter=proof)
    assert again["budget_receipt"] != row["budget_receipt"]
    assert again["prepaid_pool_id"] == row["prepaid_pool_id"]


def test_partial_provider_usage_is_not_a_host_delivery_or_an_invoice(lab):
    p = lab.project(native("a"))
    proof = allow(lab.db, p.id)
    o = claim(lab, p, "a")
    job = bridge.prepare(lab.db, o, "cut", approved=True, meter=proof)
    aid = o["attempt_id"]
    bridge.finish(lab.db, o, job["run_id"], None, CLEAN)
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, o, "too-early", approved=True, meter=proof)
    data = dict(reservation=job["budget_receipt"], usage=USAGE, response_sha256="4"*64,
                model="a1", finish_reason="max_tokens")
    for diff in ({"reservation": "other"}, {"usage": {"status": "UNAVAILABLE"}}, {"model": "bad"},
                 {"response_sha256": ""}, {"finish_reason": "success"}):
        with pytest.raises(HTTPException):
            bridge.record_partial(lab.db, aid, job["run_id"], **{**data, **diff})
    r = bridge.record_partial(lab.db, aid, job["run_id"], **data)
    assert r["tokens"] == 14 and r["status"] == "TRUNCATED" and r["cost_status"] == "PENDING"
    assert r == bridge.record_partial(lab.db, aid, job["run_id"], **data)
    with pytest.raises(HTTPException):
        bridge.record_partial(lab.db, aid, job["run_id"], **{**data, "response_sha256": "3"*64})
    with pytest.raises(HTTPException):
        bridge.apply_reply(o, job["run_id"])
    assert not lab.db.list("artifacts")
    assert lab.db.get("attempts", aid)["reconciliation_status"] == "PENDING"
    again = bridge.prepare(lab.db, o, "new", approved=True, meter=proof)
    assert again["budget_receipt"] != data["reservation"]
    grant = lab.db.get("settings", meter._WINDOW)
    assert grant["cash_reserved_micros"] == 20_000_000
    assert again["prepaid_pool_id"] == job["prepaid_pool_id"] == proof["window_id"]
    assert "cash_reserved_micros" not in again and "cash_reserved_micros" not in job
    bridge.finish(lab.db, o, again["run_id"], None, CLEAN)
    bridge.reconcile(lab.db, aid, job["run_id"], USAGE, 12_000_000, "invoice:first")
    with pytest.raises(HTTPException):
        bridge.reconcile(lab.db, aid, again["run_id"], USAGE, 12_000_000, "invoice:second")
    bridge.reconcile(lab.db, aid, again["run_id"], USAGE, 8_000_000, "invoice:corrected")
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, o, "exhausted", approved=True, meter=proof)
