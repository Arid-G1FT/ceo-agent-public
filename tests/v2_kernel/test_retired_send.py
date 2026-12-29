"""An obsolete native seat may settle only its recorded model send."""
from os import getpid

import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_host_native_dispatch import claim, declare, ident
from tests.v2_kernel.test_native_retry import ROUTE
from tests.v2_kernel.test_native_send import change, gate, signal
from tests.v2_kernel.test_start_conditions import (
    NOTICE, SOURCE, activation, prepared, proof, review, review_request, supplement,
)
from tests.v2_kernel.test_unchecked_start import gated


@pytest.fixture
def conditional_seat(client, tmp_path):
    pid, mid, tasks, saved, judge = prepared(client, tmp_path)
    accepted = review(client, judge, review_request(judge, saved, proof(saved)))
    reserved = gated(client, pid, "worker", native_route=ROUTE)
    assert reserved.status_code == 200, reserved.text
    seat = reserved.json()
    assert seat["task_id"] == tasks[NOTICE]["task_id"]
    assert activation(client, pid, seat).status_code == 200

    def withdraw():
        supplement(client, mid, tasks[SOURCE], judge, accepted, "撤回第四座复核信息，等待新材料。")
        row = Store().get("settings", seat["setting_id"])
        assert row["status"] == "SUPERSEDED" and row["inspection_changed"]

    return pid, seat, withdraw


def assert_retired(client, pid, seat, attempt):
    assert activation(client, pid, seat).status_code == 409
    assert activation(client, pid, seat, observe=True).status_code == 409
    cap = declare(client, seat["child_id"], seat["tools"])
    assert claim(client, seat, cap, seat["child_id"], seat["dispatch_id"]).status_code == 409
    next_seat = gated(client, pid, attempt, native_route=ROUTE).json()
    assert next_seat["dispatch"] is False and next_seat["status"] == "WAITING_FOR_EVIDENCE"
    db = Store()
    assert not db.list("host_work_orders", "task_id", seat["task_id"])
    slots = [s for s in db.list("settings", "native_dispatch_project", pid) if s["task_id"] == seat["task_id"]]
    assert [(s["dispatch_id"], s["status"]) for s in slots] == [(seat["dispatch_id"], "SUPERSEDED")]


@pytest.mark.parametrize("timing", ["close before withdrawal", "withdrawal before close"])
def test_withdrawal_keeps_only_the_exact_close_available(client, conditional_seat, timing):
    pid, seat, withdraw = conditional_seat
    assert activation(client, pid, seat, observe=True).json()["model_step"] == "READY"
    send = gate(1)
    opened = signal(client, pid, seat, send)
    assert opened.status_code == 200 and opened.json()["send"] == {**send, "state": "HELD"}
    assert [change(client, pid, system).status_code for system in (False, True)] == [409, 409]

    expected_close = {**opened.json(), "send": {**send, "state": "CLOSED"}, "model_step": "CLOSED"}
    if timing == "close before withdrawal":
        assert signal(client, pid, seat, send, "finish").json() == expected_close
    withdraw()
    assert_retired(client, pid, seat, "after-withdrawal")

    db = Store()
    before = db.get("settings", seat["setting_id"])["native_send"]
    later = gate(2)
    for wrong in (gate(1), {**send, "host_pid": getpid() + 1}, {**send, "generation": 2}, later):
        assert signal(client, pid, seat, wrong, "finish").status_code == 409
    for patch, status in (
        ({"message_id": "another message"}, 409),
        ({"child_id": "another child"}, 403),
        ({"identity": ident("another root")}, 403),
        ({"dispatch_id": "unknown dispatch"}, 404),
    ):
        assert signal(client, pid, seat, send, "finish", **patch).status_code == status
    assert db.get("settings", seat["setting_id"])["native_send"] == before
    if timing == "withdrawal before close":
        assert [change(client, pid, system).status_code for system in (False, True)] == [409, 409]

    closed = signal(client, pid, seat, send, "finish")
    assert closed.status_code == 200, closed.text
    assert closed.json() == expected_close
    assert [change(client, pid, system).status_code for system in (False, True)] == [200, 200]
    assert db.get("projects", pid)["status"] == "PAUSED"
    assert client.get("/api/v1/system/status").json()["execution_enabled"] is False
    assert signal(client, pid, seat, send, "finish").json() == expected_close
    assert signal(client, pid, seat, later).status_code == 409
    assert [change(client, pid, system, False).status_code for system in (True, False)] == [200, 200]
    assert signal(client, pid, seat, send).status_code == 409
    assert signal(client, pid, seat, later).status_code == 409
    assert_retired(client, pid, seat, "after-resume")
    row = db.get("settings", seat["setting_id"])
    assert row["native_send"] == expected_close["send"] and row["message_id"] == "native"


@pytest.mark.parametrize("send_state", ["no observation", "no send", "paused"])
def test_withdrawal_cannot_create_a_close_for_an_unstarted_send(client, conditional_seat, send_state):
    pid, seat, withdraw = conditional_seat
    send = gate(1)
    if send_state != "no observation":
        assert activation(client, pid, seat, observe=True).json()["model_step"] == "READY"
    if send_state == "paused":
        assert change(client, pid, False).status_code == 200
        assert signal(client, pid, seat, send).json()["send"] == {**send, "state": "PAUSED"}

    withdraw()
    db = Store()
    before = db.get("settings", seat["setting_id"]).get("native_send")
    assert (before or {}).get("state") == ("PAUSED" if send_state == "paused" else None)
    assert signal(client, pid, seat, send, "finish").status_code == 409
    assert signal(client, pid, seat, send).status_code == 409
    assert db.get("settings", seat["setting_id"]).get("native_send") == before
    if send_state == "paused":
        assert change(client, pid, False, False).status_code == 200
    assert_retired(client, pid, seat, "still-retired")
