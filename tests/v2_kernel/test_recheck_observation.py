"""Route-aware DSH children repeat the same launch observation before each step."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, ident
from tests.v2_kernel.test_native_retry import ROUTE
from tests.v2_kernel.test_reviewed_inputs import take
from tests.v2_kernel.test_start_condition_edges import claim_recheck
from tests.v2_kernel.test_start_conditions import (
    NOTICE, PENDING, READY, SOURCE, activation, prepared, proof, report_block, review,
    review_request, submit, supplement,
)
from tests.v2_kernel.test_unchecked_start import gated


@pytest.mark.parametrize("outcome", ["unclaimed", "blocked", "reviewed"])
def test_new_note_preserves_only_the_claimed_inspection(client, tmp_path, outcome):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    receipt = review(client, seat, review_request(seat, submitted))
    first = supplement(client, mid, tasks[SOURCE], seat, receipt)
    old = gated(client, pid, "inspect", recheck=first, native_route=ROUTE).json()
    assert old["native_route"] == ROUTE and old["check_before_start"]
    assert activation(client, pid, old).json()["status"] == "READY"
    started = activation(client, pid, old, observe=True).json()
    assert started["status"] == "STARTED" and started["model_step"] == "READY"
    assert activation(client, pid, old, observe=True).json() == started
    cap = declare(client, old["child_id"], ("text",))
    if outcome != "unclaimed":
        order = claim(client, old, cap, old["child_id"], old["dispatch_id"]).json()
        assert order["task_input"]["supplement"] == {"message_id": first["message_id"], "content": READY}

    latest = supplement(client, mid, tasks[SOURCE], seat, receipt, "第四座复测记录已更新，请重新核对。", key="latest")
    repeat = activation(client, pid, old, observe=True)
    if outcome == "unclaimed":
        assert repeat.status_code == 409
        assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).status_code == 409
    else:
        assert repeat.status_code == 200 and repeat.json() == started, repeat.text
        assert gated(client, pid, "too-soon", recheck=latest, native_route=ROUTE).status_code == 409
        assert activation(client, pid, dict(old, child_id="other"), observe=True).status_code == 403
        changed = {"identity": ident("root"), "child_id": old["child_id"],
                   "dispatch_id": old["dispatch_id"], "message_id": "different"}
        assert client.post(f"/api/v2/host/projects/{pid}/dispatch-observed", json=changed).status_code == 409
        assert client.post("/api/v1/system/pause", json={"enabled": False}).json()["pause_new_execution"]
        assert activation(client, pid, old, observe=True).json() == dict(started, model_step="PAUSED")
        assert not client.post("/api/v1/system/pause", json={"enabled": True}).json()["pause_new_execution"]
        assert activation(client, pid, old, observe=True).json() == started
        assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).json() == order
        if outcome == "blocked":
            report_block(client, order)
        else:
            report = submit(client, order, READY)
            verifier = take(client, pid, tmp_path, "check-old", "reviewer")
            assert verifier["review"]["supplement"] == order["task_input"]["supplement"]
            review(client, verifier, review_request(verifier, report, proof(report)), 409)
            review(client, verifier, dict(review_request(verifier, report), conclusion="CHANGES_REQUESTED"))

    assert not dispatch(client, pid, tmp_path, key="no-notice").json()["dispatch"]
    assert gated(client, pid, "stale", recheck=first, native_route=ROUTE).status_code == 409
    fresh = gated(client, pid, "replace", recheck=latest, native_route=ROUTE).json()
    assert fresh["dispatch"] and fresh["child_id"] != old["child_id"]
    assert not gated(client, pid, "replace", recheck=latest, native_route=ROUTE).json()["dispatch"]
    current = claim_recheck(client, pid, fresh)
    assert current["task_input"]["supplement"] == {k: latest[k] for k in ("message_id", "content")}
    assert activation(client, pid, old, observe=True).status_code == 409
    assert gated(client, pid, "duplicate", recheck=latest, native_route=ROUTE).status_code == 409
    assert not Store().list("host_work_orders", "task_id", tasks[NOTICE]["task_id"])
    report = submit(client, current, READY)
    verifier = take(client, pid, tmp_path, "check-new", "reviewer")
    review(client, verifier, review_request(verifier, report, proof(report)))
    assert take(client, pid, tmp_path, "release")["task_id"] == tasks[NOTICE]["task_id"]
    assert not dispatch(client, pid, tmp_path, key="again").json()["dispatch"]
