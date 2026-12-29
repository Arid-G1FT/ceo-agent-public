"""Recovery relies on the Kernel's recorded preflight, never on an absence of native status."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, ident, observed
from tests.v2_kernel.test_reviewed_inputs import start
from tests.v2_kernel.test_start_conditions import activation, setup_plan


def gated(client, pid, key, root="root", **fields):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-next", json={
        "identity": ident(root), "request_key": key, "require_preflight": True, **fields})


def initial(client):
    pid, _, body = setup_plan(client, conditional=False)
    start(client, pid, body)
    return pid


def test_reloaded_root_can_reconcile_only_the_exact_never_released_reservation(client, tmp_path):
    pid = initial(client)
    old = gated(client, pid, "first").json()
    assert old["check_before_start"] is True
    lookup = {"reconcile_dispatch_id": old["dispatch_id"]}
    assert gated(client, pid, "other", root="another", **lookup).status_code == 403
    assert gated(client, pid, "mixed", retry_task_id="task", retry_attempt_id="previous", **lookup).status_code == 400
    assert gated(client, pid, "first", **lookup).json()["status"] == "ALREADY_RESERVED"
    assert not dispatch(client, pid, tmp_path, key="ordinary").json()["dispatch"]
    assert activation(client, pid, old, observe=True).status_code == 409
    expected = {"dispatch": False, "dispatch_id": old["dispatch_id"], "status": "NOT_STARTED", "retry": False}
    assert gated(client, pid, "reconcile", **lookup).json() == expected
    assert activation(client, pid, old).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    fresh = gated(client, pid, "new").json()
    assert fresh["task_id"] == old["task_id"] and fresh["child_id"] != old["child_id"]
    assert gated(client, pid, "reconcile", **lookup).json() == expected
    assert not gated(client, pid, "duplicate").json()["dispatch"]
    assert activation(client, pid, fresh).status_code == 200
    observed(client, pid, fresh)
    cap = declare(client, fresh["child_id"], ("text",))
    assert claim(client, fresh, cap, fresh["child_id"], fresh["dispatch_id"]).status_code == 201
    assert len(Store().get("tasks", old["task_id"])["attempt_ids"]) == 1


@pytest.mark.parametrize("state", ["legacy", "unknown", "observed", "claimed"])
def test_never_infer_non_start_after_a_grant_or_for_old_protocol(client, tmp_path, state):
    pid = initial(client)
    old = (dispatch(client, pid, tmp_path) if state == "legacy" else gated(client, pid, "old")).json()
    if state != "legacy":
        assert activation(client, pid, old).status_code == 200
    if state in ("observed", "claimed"):
        observed(client, pid, old)
    if state == "claimed":
        cap = declare(client, old["child_id"], ("text",))
        assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).status_code == 201
    reply = gated(client, pid, "reconcile", reconcile_dispatch_id=old["dispatch_id"])
    assert reply.status_code == 409
    assert not Store().get("settings", old["setting_id"]).get("stopped_before_start")
    assert not gated(client, pid, "plain").json()["dispatch"]


def test_start_grant_and_reconciliation_are_mutually_exclusive(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    pid = initial(client)
    old = gated(client, pid, "reserve").json()
    barrier = Barrier(2, timeout=10)

    def ready():
        barrier.wait()
        return activation(client, pid, old).status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        check = pool.submit(ready)
        barrier.wait()
        reply = gated(client, pid, "reconcile", reconcile_dispatch_id=old["dispatch_id"])
        grant = check.result(timeout=15)
    assert (grant, reply.status_code) in ((200, 409), (409, 200))
    stored = Store().get("settings", old["setting_id"])
    assert stored["start_checked"] is (grant == 200)
    assert bool(stored.get("stopped_before_start")) is (grant == 409)
    observed_status = activation(client, pid, old, observe=True).status_code
    assert observed_status == grant
    assert gated(client, pid, "ordinary").json()["dispatch"] is (grant == 409)


def test_reconcile_a_stopped_retry_after_its_prerequisite_is_replaced(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import take
    from tests.v2_kernel.test_start_condition_edges import claim_recheck
    from tests.v2_kernel.test_start_conditions import (
        READY, SOURCE, prepared, proof, recheck, report_block, review, review_request, submit, supplement,
    )

    pid, mid, tasks, report, seat = prepared(client, tmp_path, named=False)
    receipt = review(client, seat, review_request(seat, report, proof(report)))
    notice = take(client, pid, tmp_path, "notice")
    report_block(client, notice)
    retry = {"retry_task_id": notice["task_id"], "retry_attempt_id": notice["attempt_id"]}
    old = gated(client, pid, "retry", **retry).json()
    lookup = {"reconcile_dispatch_id": old["dispatch_id"]}
    paused = gated(client, pid, "not-started", **lookup).json()
    assert paused["status"] == "NOT_STARTED" and "continuation" not in paused

    note = supplement(client, mid, tasks[SOURCE], seat, receipt, READY + "已补充日期。")
    update = claim_recheck(client, pid, recheck(client, pid, note).json())
    assert not gated(client, pid, "waiting", **retry).json()["dispatch"]
    current = submit(client, update, note["content"])
    judge = take(client, pid, tmp_path, "review-new", "reviewer")
    review(client, judge, review_request(judge, current, proof(current)))

    action = gated(client, pid, "check-latest", **lookup).json()
    assert not action["dispatch"] and action.get("continuation") == "RETRY"
    assert not gated(client, pid, "no-implied-retry").json()["dispatch"]
    assert activation(client, pid, old).status_code == 409
    replacement = gated(client, pid, "explicit", **retry).json()
    assert replacement["dispatch"] and replacement["dispatch_id"] != old["dispatch_id"]
    assert claim_recheck(client, pid, replacement)["task_id"] == notice["task_id"]
    assert "continuation" not in gated(client, pid, "stale", **lookup).json()
    assert not gated(client, pid, "another", **retry).json()["dispatch"]
