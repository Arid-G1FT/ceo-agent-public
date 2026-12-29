"""Late observation uses synthetic Host claims, original files and independent reviews."""
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from services.control_plane import learning, learning_bridge as bridge
from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v3.test_frozen_learning_bridge import claim, packet, project_fixture, review
from tests.v3.test_scoped_learning import candidate, publish


APPLICATION = "learning-application.json"


def published_project(client, monkeypatch):
    proposal = packet()
    pid, cap, tasks, refs = project_fixture(client, monkeypatch, proposal)
    sources = [{"type": "review", "id": rid} for rid in refs]
    item = publish(client, candidate(client, pid, refs=sources, proposed_steps=proposal["steps"]))
    return pid, item["candidate_id"], cap, tasks


def retire(client, pid, cid, cap, tasks):
    bad = claim(client, cap, tasks[5])
    rid = review(client, bad, "delivery.json", {}, "UNVERIFIED")
    rolled = bridge.observe(pid, cid, rid)
    assert rolled["rollback"] and rolled["adoption"] == "UNKNOWN"
    assert Store().get("learning_candidates", cid)["status"] == "RETIRED"
    return rid, rolled


def test_retired_replay_is_idempotent_and_only_adds_the_historical_receipt(client, monkeypatch, capsys):
    db = Store()
    other, other_cid, other_cap, other_tasks = published_project(client, monkeypatch)
    foreign = claim(client, other_cap, other_tasks[3])
    foreign_rid = review(client, foreign, APPLICATION, bridge.apply_order(foreign, bridge.planned_rows(foreign)))

    pid, cid, cap, tasks = published_project(client, monkeypatch)
    order = claim(client, cap, tasks[3])
    assert order["task_input"] == foreign["task_input"]
    computed = bridge.apply_order(order, bridge.planned_rows(order))
    rollback_id, rollback = retire(client, pid, cid, cap, tasks)
    rid = review(client, order, APPLICATION, computed)
    attempt = db.get("attempts", order["attempt_id"])
    artifact = db.get("artifacts", attempt["artifact_ids"][0])
    key = "frozen-adoption/v2:" + learning.digest([cid, rid])

    def state():
        return (db.events(pid), db.events(other), [db.list(table) for table in (
            "learning_candidates", "playbooks", "tasks", "attempts", "host_work_orders", "reviews",
            "host_reviews", "artifacts", "evidence", "decisions", "grants", "policy_grants")])

    before, settings = state(), db.list("settings")
    assert not db.list("settings", "setting_id", key)
    first = bridge.observe(pid, cid, rid)
    assert bridge.main(["observe", pid, cid, rid]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert first == receipt == {
        "adoption": "REVIEWED_REPLAY_MATCH", "review": "PASSED", "rollback": False,
        "review_id": rid, "production_effect": "UNKNOWN", "receipt_hash": artifact["sha256"],
    }
    assert bridge.observe(pid, cid, rid) == receipt
    assert bridge.observe(pid, cid, rollback_id) == rollback
    with pytest.raises(HTTPException):
        bridge.observe(pid, cid, foreign_rid)
    with pytest.raises(ValueError):
        bridge.observe(pid, other_cid, rid)
    with pytest.raises(ValueError):
        bridge.observe(other, other_cid, foreign_rid)
    assert client.post(f"/api/v1/learning/candidates/{cid}/observe", json={"review_id": rid}).status_code == 409
    assert state() == before
    saved, = db.list("settings", "setting_id", key)
    assert saved["receipt"] == receipt and db.list("settings") == settings + [saved]
    assert claim(client, cap, tasks[6])["playbook"]["playbook_id"] is None
    assert claim(client, other_cap, other_tasks[6])["playbook"] == foreign["playbook"]


def test_same_name_and_replaced_input_do_not_establish_adoption(client, monkeypatch):
    db = Store()
    pid, cid, cap, tasks = published_project(client, monkeypatch)
    order = claim(client, cap, tasks[3])
    computed = bridge.apply_order(order, bridge.planned_rows(order))
    db.update("tasks", tasks[4]["task_id"], {k: tasks[3][k] for k in ("title", "description")})
    sibling = claim(client, cap, tasks[4])
    assert sibling["task_input"] == order["task_input"]
    ordinary = claim(client, cap, tasks[7])
    delivery = claim(client, cap, tasks[8])
    substituted = {**order, "task_input": ordinary["task_input"]}
    retire(client, pid, cid, cap, tasks)

    borrowed = review(client, sibling, APPLICATION, computed)
    missing = review(client, delivery, "delivery.json", {"delivered": True})
    wrong_input = review(client, order, APPLICATION, bridge.apply_order(substituted, bridge.planned_rows(ordinary)))
    original = review(client, ordinary, APPLICATION, bridge.apply_order(ordinary, bridge.planned_rows(ordinary)))
    settings = db.list("settings")
    for rid in (borrowed, wrong_input, missing):
        receipt = bridge.observe(pid, cid, rid)
        assert receipt["adoption"] == "UNKNOWN" and receipt["receipt_hash"] is None
        assert not receipt["rollback"] and receipt["production_effect"] == "UNKNOWN"
    assert db.list("settings") == settings
    assert bridge.observe(pid, cid, original)["adoption"] == "INDETERMINATE_SAME_OUTPUT"


@pytest.mark.parametrize("damage", ["order", "lease", "pin", "attempt", "superseded", "review", "stamps", "original"])
def test_incomplete_history_is_never_registered(client, monkeypatch, damage):
    db = Store()
    pid, cid, cap, tasks = published_project(client, monkeypatch)
    order = claim(client, cap, tasks[3])
    aid = order["attempt_id"]
    retire(client, pid, cid, cap, tasks)
    rid = review(client, order, APPLICATION, bridge.apply_order(order, bridge.planned_rows(order)))
    if damage == "order":
        db.update("host_work_orders", aid, {"order": {**order, "attempt_id": "another-order"}})
    elif damage == "lease":
        db.update("host_work_orders", aid, {"order": {**order, "lease_id": "another-lease"}})
    elif damage == "pin":
        book = {**order["playbook"], "version": order["playbook"]["version"] + 1}
        db.update("host_work_orders", aid, {"order": {**order, "playbook": book}})
        db.update("attempts", aid, {"playbook": book})
    elif damage == "attempt":
        db.update("attempts", aid, {"playbook": {}})
    elif damage == "superseded":
        db.update("tasks", order["task_id"], {"attempt_ids": [aid, "newer"]})
    elif damage == "review":
        db.update("attempts", aid, {"review_id": "another-review"})
    elif damage == "stamps":
        receipt = db.get("host_reviews", rid)
        receipt.pop("artifact_stamps")
        db.put("host_reviews", receipt)
    elif damage == "original":
        ref = db.get("attempts", aid)["artifact_ids"][0]
        Path(db.get("artifacts", ref)["storage_path"]).write_bytes(b"{}")

    settings = db.list("settings")
    if damage == "stamps":
        assert bridge.observe(pid, cid, rid)["adoption"] == "UNKNOWN"
    else:
        with pytest.raises((ValueError, HTTPException)):
            bridge.observe(pid, cid, rid)
    assert db.list("settings") == settings
