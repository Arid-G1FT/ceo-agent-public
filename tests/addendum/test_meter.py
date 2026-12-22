"""Synthetic copies of both existing project books. No real billing or credential access."""
from datetime import timedelta
import json

from fastapi import HTTPException
import pytest

from packages.contracts.schemas import now


@pytest.fixture
def books(lab, monkeypatch):
    from adapters.executors.kimi_code import provider
    monkeypatch.setattr(provider, "ROOT", lab.tmp)
    main = lab.tmp / "data" / "real-usage-ledger.json"
    history = main.with_name("real-parallel-usage-ledger.json")
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(main))
    main.parent.mkdir()
    empty = {"request_count": 0, "reserved_tokens": 0, "total_tokens": 0, "cash_cost_cny": 0, "records": []}
    main.write_text(json.dumps(empty))
    history.write_text(json.dumps({**empty, "total_tokens": 500, "request_count": 59}))
    return main, history


def proof():
    return {"evidence_sha256": "d" * 64, "single_request": True, "cash_limit_cny": 0, "max_tokens": 800}


def test_real_routes_require_bound_zero_cost_approval_and_shared_books(lab, books, monkeypatch):
    from services.control_plane import routing
    route = {"provider": "fixture", "model": "demo"}
    p = lab.project({"key": "a", "routing_policy": {"routes": [route], "max_call_tokens": 800}})
    grant = dict(tokens=2000, requests=2, expires=now()+timedelta(minutes=3))
    with pytest.raises(HTTPException):
        routing.authorize(lab.db, p.id, [route], **grant)
    routing.authorize(lab.db, p.id, [route], **grant, meter=proof())
    actor = lab.cap("child", "dsh", model="demo")
    a = lab.claim(p.tasks["a"], actor)
    body = dict(route=route, step=1, turn=1, session_id=a["identity"]["provider_session_id"])
    main, history = books
    original = history.read_bytes()
    accepted = lab.command(a, "route-reserve", call_id="one", **body)
    assert accepted["dispatch"] and accepted["budget_receipt"]
    assert json.loads(main.read_text())["reserved_tokens"] == 800
    usage = {"status": "OBSERVED", "input_tokens": 44, "output_tokens": 5, "source_ref": "fixture:usage"}
    lab.command(a, "route-settle", actual=route, observation="DSH_ADAPTER", call_id="one",
                usage=usage, outcome="SUCCESS")
    assert json.loads(main.read_text())["reserved_tokens"] == 800
    with pytest.raises(HTTPException):
        routing.reconcile(lab.db, a["attempt_id"], "one", usage, 1, "paid")
    routing.reconcile(lab.db, a["attempt_id"], "one", usage, 0, "free-tier:zero")
    assert json.loads(main.read_text())["reserved_tokens"] == 0
    assert json.loads(main.read_text())["total_tokens"] == 49
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "100")
    lab.command(a, "route-reserve", 429, call_id="two", **body)
    assert history.read_bytes() == original
    assert len(json.loads(main.read_text())["records"]) == 1


def test_native_reservation_fails_closed_without_both_books(lab, books):
    from adapters.executors.native import bridge
    p = lab.project({"key": "a", "charter": {"network": "host_policy"}})
    a = bridge.claim(p.tasks["a"], "codex", "demo/1", "demo", "first")
    main, history = books
    history.unlink()
    with pytest.raises(HTTPException) as error:
        bridge.prepare(lab.db, a, "run", approved=True, meter=proof())
    assert error.value.status_code == 429
    assert not lab.db.get("host_work_orders", a["attempt_id"]).get("native_runs")
    assert not json.loads(main.read_text())["records"]


def test_native_budget_reconciled_from_authoritative_evidence(lab, books):
    from adapters.executors.native import bridge
    p = lab.project({"key": "a", "charter": {"network": "host_policy"}})
    a = bridge.claim(p.tasks["a"], "codex", "demo/1", "demo", "first")
    run = bridge.prepare(lab.db, a, "run", approved=True, meter=proof())
    assert run["reserved_tokens"] == 800 and run["budget_receipt"]
    bridge.finish(lab.db, a, run["run_id"], None, {"status": "CLEANED", "active": 0, "scratch_removed": True})
    assert json.loads(books[0].read_text())["reserved_tokens"] == 800
    usage = {"status": "OBSERVED", "input_tokens": 10, "output_tokens": 20, "source_ref": "meter:1"}
    bridge.reconcile(lab.db, a["attempt_id"], run["run_id"], usage, 0, "invoice:1")
    assert json.loads(books[0].read_text())["total_tokens"] == 30
    with pytest.raises(HTTPException):
        bridge.reconcile(lab.db, a["attempt_id"], run["run_id"], usage, 0, "another")


def test_invalid_receipt_does_not_strand_local_cleanup(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "a", "charter": {"network": "host_policy"}})
    a = bridge.claim(p.tasks["a"], "codex", "demo/1", "demo", "first")
    run = bridge.prepare(lab.db, a, "run", approved=True)
    record = bridge.finish(lab.db, a, run["run_id"], {"usage": {"status": "invalid"}},
                           {"status": "CLEANED", "active": 0, "scratch_removed": True})
    assert record["status"] == "INVALID_RECEIPT"
    assert not lab.db.get("host_work_orders", a["attempt_id"])["native_active"]
    assert lab.db.get("attempts", a["attempt_id"])["cleanup_status"] == "CLEANED"


def test_parallel_metered_siblings_share_the_original_limits_and_hold_unknowns(lab, books):
    from concurrent.futures import ThreadPoolExecutor
    from services.control_plane import routing
    main, history = books
    history.write_text(json.dumps({**json.loads(history.read_text()), "request_count": 50}))
    routes = [{"provider": name, "model": name} for name in ("a", "b", "c")]
    spec = {"routes": routes, "max_call_tokens": 800}
    p = lab.project(*({"key": name, "routing_policy": spec} for name in "abc"))
    routing.authorize(lab.db, p.id, routes, requests=4, tokens=2400, expires=now()+timedelta(minutes=5),
                      meter=proof(), parallel=True)
    orders = [lab.claim(p.tasks[name], lab.cap(name, "dsh", model=name)) for name in "abc"]
    def take(i, expected=200):
        a = orders[i]
        return lab.command(a, "route-reserve", expected, step=1, turn=1, route=routes[i],
                           session_id=a["identity"]["provider_session_id"], call_id=f"call-{i}")
    with ThreadPoolExecutor(2) as clients:
        one, two = list(clients.map(take, [0, 1]))
    assert one["budget_receipt"] != two["budget_receipt"]
    assert json.loads(main.read_text())["reserved_tokens"] == 1600
    usage = {"status": "OBSERVED", "input_tokens": 11, "output_tokens": 23, "source_ref": "fixture:1"}
    lab.command(orders[0], "route-settle", actual=routes[0], observation="DSH_ADAPTER", call_id="call-0",
                usage=usage, outcome="SUCCESS")
    take(2, 429)
    assert json.loads(main.read_text())["request_count"] == 2
    routing.reconcile(lab.db, orders[0]["attempt_id"], "call-0", usage, 0, "invoice:1")
    assert take(2)["dispatch"]
    ledger = json.loads(main.read_text())
    assert ledger["total_tokens"] == 34 and ledger["reserved_tokens"] == 1600
    assert ledger["request_count"] == 3


def test_parallel_admission_never_borrows_an_unknown_or_expired_reservation(lab, books):
    from services.control_plane import routing
    main, history = books
    history.write_text(json.dumps({**json.loads(history.read_text()), "request_count": 50}))
    route = {"provider": "p", "model": "m"}
    policy = {"routes": [route], "max_call_tokens": 800}
    p = lab.project({"key": "a", "routing_policy": policy}, {"key": "b", "routing_policy": policy})
    routing.authorize(lab.db, p.id, [route], requests=5, tokens=2400, expires=now()+timedelta(minutes=5),
                      meter=proof(), parallel=True)
    a, b = [lab.claim(p.tasks[k], lab.cap(k, "dsh", model="m")) for k in "ab"]
    def take(o, status):
        return lab.command(o, "route-reserve", status, step=1, turn=1, route=route,
                           session_id=o["identity"]["provider_session_id"], call_id="job")
    take(a, 200)
    lab.post(f"/attempts/{a['attempt_id']}/cancel", {})
    take(b, 429)
    assert json.loads(main.read_text())["request_count"] == 1
    assert json.loads(main.read_text())["reserved_tokens"] == 800


@pytest.mark.parametrize("condition", ["default", "other_project", "history_hold", "cap", "token_bound"])
def test_nonmatching_managed_reservations_remain_exclusive(lab, books, condition):
    from services.control_plane import routing
    main, history = books
    history.write_text(json.dumps({**json.loads(history.read_text()),
        "request_count": 59 if condition == "cap" else 40,
        "total_tokens": 119000 if condition == "token_bound" else 0}))
    route = {"provider": "p", "model": "m"}
    policy = {"routes": [route], "max_call_tokens": 800}
    def project():
        p = lab.project({"key": "a", "routing_policy": policy}, {"key": "b", "routing_policy": policy})
        routing.authorize(lab.db, p.id, [route], requests=5, tokens=2400, expires=now()+timedelta(minutes=5),
                          meter=proof(), parallel=condition != "default")
        return p
    p = project()
    q = project() if condition == "other_project" else p
    def take(task, actor, status):
        work = lab.claim(task, lab.cap(actor, "dsh", model="m"))
        return lab.command(work, "route-reserve", status, step=1, turn=1, route=route,
                           session_id=work["identity"]["provider_session_id"], call_id="job")
    take(p.tasks["a"], "a", 200)
    if condition == "history_hold":
        history.write_text(json.dumps({**json.loads(history.read_text()), "reserved_tokens": 1}))
    before = main.read_bytes(), history.read_bytes()
    take(q.tasks["b"], "b", 429)
    assert (main.read_bytes(), history.read_bytes()) == before
