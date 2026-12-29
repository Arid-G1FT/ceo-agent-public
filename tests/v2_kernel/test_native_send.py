"""Model dispatch and both pause commands share one command lock."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
from threading import Barrier
from uuid import uuid4

import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_host_native_dispatch import ident
from tests.v2_kernel.test_reviewed_inputs import take
from tests.v2_kernel.test_start_conditions import activation, READY, submit
from tests.v2_kernel.test_unchecked_start import gated, initial


def launch(client, tmp_path, phase="worker"):
    pid = initial(client)
    if phase == "reviewer":
        submit(client, take(client, pid, tmp_path, "source"), READY)
    route = {"provider": "offline", "model": "fixture"}
    seat = gated(client, pid, "reserved", native_route=route).json()
    assert seat["phase"] == phase
    assert activation(client, pid, seat).status_code == 200
    assert activation(client, pid, seat, observe=True).json()["model_step"] == "READY"
    return pid, seat


def change(client, pid, system, pause=True):
    if system:
        return client.post("/api/v1/system/pause", json={"enabled": not pause})
    return client.post(f"/api/v1/projects/{pid}/" + ("pause" if pause else "resume"))


def gate(generation, **extra):
    return {"generation": generation, "send_id": str(uuid4()), "host_pid": os.getpid(), **extra}


def signal(client, pid, seat, send, operation="begin", **patch):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-observed", json={
        "identity": ident("root"), "dispatch_id": seat["dispatch_id"], "child_id": seat["child_id"],
        "message_id": "native", "send": {**send, "operation": operation}, **patch})


@pytest.mark.parametrize("phase", ["worker", "reviewer"])
@pytest.mark.parametrize("system", [False, True])
def test_pause_and_send_have_one_winner(client, tmp_path, phase, system):
    pid, seat = launch(client, tmp_path, phase)
    send = gate(1)
    sync = Barrier(2, timeout=10)

    def begin():
        sync.wait()
        return signal(client, pid, seat, send)

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(begin)
        sync.wait()
        pause = change(client, pid, system)
        observed = task.result(timeout=15)
    assert observed.status_code == 200
    receipt = observed.json()
    assert receipt["message_id"] == "native" and receipt["send"]["send_id"] == send["send_id"]
    assert (receipt["send"]["state"], receipt["model_step"], pause.status_code) in (
        ("HELD", "READY", 409), ("PAUSED", "PAUSED", 200))
    assert signal(client, pid, seat, send).status_code == 409
    if pause.status_code == 409:
        assert "send" in pause.json()["detail"]
        assert activation(client, pid, seat, observe=True).json()["model_step"] == "READY"
        assert signal(client, pid, seat, send, "finish").json()["send"]["state"] == "CLOSED"
        assert change(client, pid, system).status_code == 200
    assert activation(client, pid, seat, observe=True).json()["model_step"] == "PAUSED"
    blocked = gate(2)
    assert signal(client, pid, seat, blocked).json()["send"]["state"] == "PAUSED"
    assert change(client, pid, system, False).status_code == 200
    assert signal(client, pid, seat, blocked).status_code == 409
    resumed = gate(3)
    assert signal(client, pid, seat, resumed).json()["send"]["state"] == "HELD"
    assert signal(client, pid, seat, resumed, "finish").status_code == 200
    assert not gated(client, pid, "duplicate").json()["dispatch"]


@pytest.mark.parametrize("phase", ["worker", "reviewer"])
def test_send_blocks_both_pauses_only_for_original_scope_and_generation(client, tmp_path, phase):
    pid, seat = launch(client, tmp_path, phase)
    other = client.post("/api/v1/projects", json={"title": "Other", "goal": "Independent"}).json()["project_id"]
    assert client.post(f"/api/v1/projects/{other}/plan", json={}).status_code in (200, 201)
    first, second = gate(1), gate(2)
    assert signal(client, pid, seat, first).json()["send"]["state"] == "HELD"
    assert signal(client, pid, seat, first).status_code == 409
    assert signal(client, pid, seat, second).status_code == 409
    assert change(client, other, False).status_code == 200
    assert signal(client, pid, seat, first, "finish").status_code == 200
    assert signal(client, pid, seat, first, "finish").json()["send"]["state"] == "CLOSED"
    assert signal(client, pid, seat, first).status_code == 409
    assert signal(client, pid, seat, second).json()["send"]["state"] == "HELD"
    assert signal(client, pid, seat, first, "finish").status_code == 409
    for patch in ({"child_id": "another"}, {"message_id": "another"}, {"identity": ident("other")}):
        assert signal(client, pid, seat, second, "finish", **patch).status_code in (403, 409)
    for wrong in (gate(2), {**second, "host_pid": os.getpid()+1}, {**second, "generation": 3}):
        assert signal(client, pid, seat, wrong, "finish").status_code == 409
    for system in (False, True):
        assert change(client, pid, system).status_code == 409
    assert client.get("/api/v1/system/status").json()["execution_enabled"] is True
    assert Store().get("projects", pid)["status"] == "ACTIVE"
    if phase == "reviewer":
        assert gated(client, pid, "new-review", recover_reviewer_dispatch_id=seat["dispatch_id"],
                     recover_reviewer_child_id=seat["child_id"],
                     recover_reviewer_attempt_id=seat["attempt_id"]).status_code == 409
    assert signal(client, pid, seat, second, "finish").status_code == 200
    assert change(client, pid, False).status_code == 200
    assert change(client, pid, True).status_code == 200


def test_cancellation_can_overtake_begin_without_an_orphan_or_new_dispatch(client, tmp_path):
    pid, seat = launch(client, tmp_path)
    cancelled = gate(1)
    assert signal(client, pid, seat, cancelled, "finish").json()["send"]["state"] == "CLOSED"
    assert signal(client, pid, seat, cancelled).status_code == 409
    assert signal(client, pid, seat, gate(3)).status_code == 409
    for patch in ({"generation": True}, {"generation": 0}, {"host_pid": -1}, {"send_id": ""}):
        assert signal(client, pid, seat, {**gate(2), **patch}).status_code == 422
    pending = gate(2)
    assert signal(client, pid, seat, pending).status_code == 200
    assert client.post(f"/api/v1/tasks/{seat['task_id']}/cancel").status_code == 200
    assert signal(client, pid, seat, pending, "finish").status_code == 200
    assert signal(client, pid, seat, gate(3)).status_code == 409
    assert change(client, pid, True).status_code == 200


@pytest.mark.parametrize("identity", ["unverified", "wrong start", "another kernel", "verified"])
def test_exit_only_drains_a_verified_local_host_and_never_asserts_non_start(client, tmp_path, monkeypatch, identity):
    if identity != "unverified" and sys.platform != "win32":
        pytest.skip("The desktop helper uses the Windows parent creation time")
    pid, seat = launch(client, tmp_path)
    with subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", "input()"], stdin=subprocess.PIPE) as proc:
        send = gate(1, host_pid=proc.pid)
        try:
            if identity != "unverified":
                from services.control_plane.owner_runtime import _process_started
                send["host_started"] = _process_started(proc.pid)
                assert send["host_started"]
                if identity == "wrong start":
                    send["host_started"] += 1
            assert signal(client, pid, seat, send).status_code == 200
            assert change(client, pid, True).status_code == 409
        finally:
            proc.communicate(b"stop\n", timeout=10)
    assert proc.returncode == 0
    if identity == "another kernel":
        monkeypatch.setattr("services.control_plane.host_dispatch._KERNEL_INSTANCE", "different")
    verified = identity == "verified"
    paused = change(client, pid, True)
    assert paused.status_code == (200 if verified else 409)
    if not verified:
        assert signal(client, pid, seat, send, "finish").status_code == 200
        assert change(client, pid, True).status_code == 200
    assert change(client, pid, True, False).status_code == 200
    assert not gated(client, pid, "again").json()["dispatch"]
    assert gated(client, pid, "unknown", reconcile_dispatch_id=seat["dispatch_id"]).status_code == 409
    assert Store().get("settings", seat["setting_id"])["status"] == "STARTED"
