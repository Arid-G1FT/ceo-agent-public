import json
import os
from pathlib import Path
import subprocess
import socket
import sys
import time
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_deerflow_worker import bridge


def test_windows_job_deadline_reclaims_blocked_gateway_and_child_only(tmp_path, monkeypatch):
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    assert native.MAX_JOB_SECONDS == 360
    program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    driver = r'''
import json, socket, subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[1])
child = "import socket,sys,time; from pathlib import Path; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); p=Path(sys.argv[1]); t=p.with_suffix('.tmp'); t.write_text(str(s.getsockname()[1])); t.replace(p); time.sleep(60)"
p = subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', child, str(root / 'child-port')], creationflags=subprocess.CREATE_NO_WINDOW)
s = socket.socket()
s.bind(('127.0.0.1', 0))
s.listen()
(root / 'root-port.tmp').write_text(str(s.getsockname()[1]))
(root / 'root-port.tmp').replace(root / 'root-port')
connection, _ = s.accept()
time.sleep(60)
'''
    def launch(job, argv):
        return job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": str(uuid4())},
                         [program, "-I", "-S", "-B", "-c", *argv], tmp_path, env)

    with native.WindowsJob() as unrelated, native.WindowsJob() as job:
        launch(unrelated, ["import time; time.sleep(60)"])
        monkeypatch.setattr(native, "MAX_JOB_SECONDS", 5)
        launch(job, [driver, str(tmp_path)])
        limit = time.monotonic() + 4
        while not all((tmp_path / name).exists() for name in ("root-port", "child-port")):
            assert time.monotonic() < limit, "deadline fixture did not become ready"
            time.sleep(.02)
        ports = [int((tmp_path / name).read_text()) for name in ("root-port", "child-port")]
        members = job.members()
        assert len(members) == 2
        with socket.create_connection(("127.0.0.1", ports[0]), timeout=8) as blocked:
            # No polling/cleanup on the foreground path while this read is blocked.
            try:
                assert blocked.recv(1) == b""
            except ConnectionResetError:
                pass
        job._watchdog.join(timeout=3)
        assert not job._watchdog.is_alive()
        assert job.deadline_observation == {"reason": "wall_clock", "limit_seconds": 5,
                                            "active_before": 2, "active": 0, "total": 2}
        assert job.accounting()["active"] == 0 and job.members() == []
        for port in ports:
            with socket.socket() as tcp:
                assert tcp.connect_ex(("127.0.0.1", port)) in (10061, 111)
        assert unrelated.accounting()["active"] == 1
        print(json.dumps({"deadline": job.deadline_observation, "ports_closed": True,
                          "unrelated_active": 1, "review_note": "未经人工抽验"}))


def test_windows_job_close_cancels_and_joins_deadline(tmp_path):
    from adapters.executors.deerflow.windows_job import WindowsJob
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    job = WindowsJob()
    try:
        program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
        job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": str(uuid4())},
                  [program, "-I", "-S", "-B", "-c", "import time; time.sleep(60)"], tmp_path, {})
        watcher = job._watchdog
        assert watcher.is_alive()
    finally:
        job.close()
    assert not watcher.is_alive() and job.handle is None
    assert job.deadline_observation is None
    job.close()


def test_windows_job_watchdog_start_failure_never_resumes_process(tmp_path, monkeypatch):
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    def fail(self):
        raise RuntimeError("watchdog fixture failed")
    monkeypatch.setattr(native.Thread, "start", fail)
    with native.WindowsJob() as job:
        program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
        marker = tmp_path / "must-not-run"
        with pytest.raises(RuntimeError, match="watchdog fixture failed"):
            job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": str(uuid4())},
                      [program, "-I", "-S", "-B", "-c", "import sys; from pathlib import Path; Path(sys.argv[1]).touch()", marker], tmp_path, {})
        assert job.accounting()["active"] == 0 and not marker.exists()


@pytest.mark.parametrize("mode", ["delayed_thread", "native_failure", "already_empty"])
def test_windows_job_deadline_fixed_before_resume_and_failure_evidence(tmp_path, monkeypatch, mode):
    from threading import Event
    from types import SimpleNamespace
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    # Delay only the deadline callback; no real waiting for the 360-second profile.
    entered, release = Event(), Event()
    offset = [0.0]
    original = native.WindowsJob._watch_deadline
    def held(self, *args):
        entered.set()
        release.wait(5)
        original(self, *args)
    monkeypatch.setattr(native.WindowsJob, "_watch_deadline", held)
    monkeypatch.setattr(native, "MAX_JOB_SECONDS", 10 if mode == "delayed_thread" else 0)
    monkeypatch.setattr(native, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + offset[0], sleep=time.sleep))
    process_handle = None
    with native.WindowsJob() as job:
        try:
            program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
            pid = job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": str(uuid4())},
                            [program, "-I", "-S", "-B", "-c", "import time; time.sleep(60)"], tmp_path, {})
            assert entered.wait(2)
            process_handle = job.windows.OpenProcess(0x00100000, False, pid)
            if mode == "delayed_thread":
                offset[0] = 20
            elif mode == "native_failure":
                def fail(*args):
                    native.c.set_last_error(5)
                    return 0
                monkeypatch.setattr(job.api, "TerminateJobObject", fail)
            else:
                assert job.terminate()["active"] == 0
            release.set()
            job._watchdog.join(timeout=2)
            assert not job._watchdog.is_alive(), "callback restarted the lifetime allowance"
            assert job.windows.WaitForSingleObject(process_handle, 2000) == 0
            if mode == "native_failure":
                assert job.handle is None
                assert job.deadline_observation == {"reason": "wall_clock", "limit_seconds": 0, "error": "PermissionError"}
            elif mode == "already_empty":
                assert job.deadline_observation is None
            else:
                assert job.deadline_observation["active"] == 0
        finally:
            release.set()
            job.close()
            if process_handle is not None:
                job.windows.CloseHandle(process_handle)


def test_windows_job_close_serializes_with_suspended_start(tmp_path, monkeypatch):
    from threading import Event, Thread
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    entered, release, closing = Event(), Event(), Event()
    errors = []
    with native.WindowsJob() as job:
        original = job.api.ResumeThread
        def held(handle):
            entered.set()
            assert release.wait(5)
            return original(handle)
        monkeypatch.setattr(job.api, "ResumeThread", held)
        program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
        def launch():
            try:
                job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": str(uuid4())},
                          [program, "-I", "-S", "-B", "-c", "import time; time.sleep(60)"], tmp_path, {})
            except BaseException as exc:
                errors.append(exc)
        def close():
            closing.set()
            job.close()
        starter, closer = Thread(target=launch), Thread(target=close)
        starter.start()
        try:
            assert entered.wait(2)
            closer.start()
            assert closing.wait(2)
            assert not job._stop.wait(.1), "close cancelled the watchdog during suspended launch"
        finally:
            release.set()
            starter.join(timeout=3)
            if closer.ident is not None:
                closer.join(timeout=3)
        assert not starter.is_alive() and not closer.is_alive() and not errors
        assert job.handle is None and not job._watchdog.is_alive()


def test_dedicated_gateway_rejects_other_attempts_and_unapproved_input():
    from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
    import hashlib
    aid = str(uuid4())
    app = FastAPI()
    @app.post("/api/threads")
    @app.post("/api/threads/{thread}/runs")
    def reached():
        return True
    client = TestClient(single_attempt_app(app, aid, "fixed-model", hashlib.sha256(b"approved").hexdigest()))
    assert client.post("/api/threads", json={"thread_id": str(uuid4())}).status_code == 403
    assert client.post("/api/threads", json={"thread_id": aid, "metadata": {"ceo_agent_attempt_id": aid}}).status_code == 200
    route = f"/api/threads/{aid}/runs"
    run = {"metadata": {"ceo_agent_attempt_id": aid}, "input": {"messages": [
        {"id": str(uuid5(UUID(aid), "fixed-model")), "role": "user", "content": "approved"}]}, "config": {"configurable": {"model_name": "fixed-model"}}}
    head = {"Idempotency-Key": aid}
    assert client.post(route, json=run, headers=head).status_code == 200
    item = run["input"]["messages"][0]
    assert client.post(route, json={**run, "input": {"messages": [{**item, "id": str(uuid4())}]}}, headers=head).status_code == 403
    assert client.post(route, json=run).status_code == 403
    assert client.post(route, json={**run, "extra": "unsafe"}, headers=head).status_code == 403
    run["input"]["messages"][0]["content"] = "other"
    assert client.post(route, json=run, headers=head).status_code == 403


def test_dedicated_job_requires_approved_fence_and_precedes_run_binding(bridge):
    worker, gateway, order, grant, _ = bridge
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-job"
    fence = order.model_dump(mode="json", include={"identity", "fencing_token", "lease_id"})
    body = {**fence, "job_id": str(uuid4())}
    assert worker.kernel.post(prefix, json=body).status_code == 403
    grant()
    worker.start(order)
    assert worker.kernel.post(prefix, json=body).status_code == 409
    assert "deerflow_job" not in worker.kernel.get(f"/api/v1/attempts/{order.attempt_id}").json()


def test_windows_job_official_gateway_and_all_descendants_reach_zero():
    if os.name != "nt":
        from adapters.executors.deerflow.windows_job import WindowsJob
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    script = Path(__file__).resolve().parents[1] / "scripts/master_deerflow_job_probe.py"
    completed = subprocess.run([sys.executable, "-B", str(script)], cwd=script.parents[1],
                               capture_output=True, text=True, encoding="utf-8", timeout=135)
    print(completed.stdout)
    assert completed.returncode == 0, completed.stderr
    proof = json.loads(completed.stdout.strip().splitlines()[-1])
    assert proof["child_pid_in_job"] and proof["root_pid_in_job"]
    assert proof["registration_preceded_launch"] and proof["live_count"] >= 2
    assert proof["cancel_http"] == 204 and proof["gateway_status"] == "interrupted"
    assert proof["active_before_termination"] >= 1 and proof["active_after_termination"] == 0
    assert proof["gateway_port_released"] and proof["child_port_released"]
    assert proof["wrong_job_rejected"] and proof["missing_live_receipt_rejected"]
    assert proof["replay_matches"] and proof["kernel_status"] == "CANCELLED"
    assert proof["process_cleanup_status"] == "CLEANED" and proof["cleanup_status"] == "UNAVAILABLE"


def test_windows_job_process_quota_is_enforced_before_launch():
    from adapters.executors.deerflow.windows_job import ExtendedLimits, WindowsJob
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    with WindowsJob() as job:
        limits = job._query(9, ExtendedLimits()).basic
        assert limits.flags == 0x2000 | 0x0008 | 0x0200
        assert limits.active_limit == 8
        assert job.accounting() == {"active": 0, "total": 0}


@pytest.mark.parametrize("field", ["flags", "active_limit"])
def test_windows_job_closes_on_process_quota_readback_mismatch(monkeypatch, field):
    from adapters.executors.deerflow.windows_job import WindowsJob
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    query, close = WindowsJob._query, WindowsJob.close
    closed = []

    def mismatch(self, kind, value):
        actual = query(self, kind, value)
        if kind == 9:
            setattr(actual.basic, field, getattr(actual.basic, field) ^ 1)
        return actual

    def observed_close(self):
        close(self)
        closed.append(self.handle)

    monkeypatch.setattr(WindowsJob, "_query", mismatch)
    monkeypatch.setattr(WindowsJob, "close", observed_close)
    with pytest.raises(RuntimeError, match="job limits differ"):
        with WindowsJob():
            pass
    assert closed == [None]


@pytest.mark.parametrize("shutdown", ["terminate", "close"])
def test_windows_job_bounds_descendants_reuses_slots_and_reclaims_them(tmp_path, shutdown):
    from adapters.executors.deerflow.windows_job import WindowsJob
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            WindowsJob()
        return
    # Avoid both venv redirectors and conhost so each fixture process consumes one slot.
    program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
    driver = r'''
import json, os, subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[1])
sys.stderr = (root / 'driver-error.log').open('w', encoding='utf8')
def wait(path):
    until = time.monotonic() + 15
    while not path.exists():
        if time.monotonic() > until:
            raise TimeoutError(str(path))
        time.sleep(.02)
child = "import os,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
def spawn(path, code=child):
    return subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', code, str(path)],
                            creationflags=subprocess.CREATE_NO_WINDOW)
(root / 'root-ready').write_text(str(os.getpid()))
wait(root / 'go')
children = []
for index in range(7):
    marker = root / ('child-' + str(index))
    children.append(spawn(marker))
    wait(marker)
overflow = root / 'overflow'
try:
    extra = spawn(overflow, "import sys; from pathlib import Path; Path(sys.argv[1]).touch()")
except OSError as error:
    rejected, error_code = True, error.winerror
else:
    rejected, error_code = extra.wait(timeout=5) != 0, None
    extra._handle.Close()
survivors = all(process.poll() is None for process in children)
children[0].terminate()
children[0].wait(timeout=5)
children[0]._handle.Close()
replacement = spawn(root / 'replacement')
wait(root / 'replacement')
proof = {'rejected': rejected, 'error_code': error_code, 'overflow_executed': overflow.exists(),
         'survivors': survivors, 'members': [os.getpid(), replacement.pid, *[p.pid for p in children[1:]]]}
(root / 'proof.tmp').write_text(json.dumps(proof), encoding='utf8')
(root / 'proof.tmp').replace(root / 'proof.json')
time.sleep(60)
'''
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if key in os.environ}
    job = WindowsJob()
    handles = []

    def wait_for(name):
        until = time.monotonic() + 30
        while not (tmp_path / name).exists():
            if not job.accounting()["active"] or time.monotonic() >= until:
                error = tmp_path / "driver-error.log"
                pytest.fail(error.read_text("utf8") if error.exists() else "fixture did not become ready")
            time.sleep(.02)

    try:
        pid = job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": str(uuid4())},
                        [program, "-I", "-S", "-B", "-c", driver, tmp_path], tmp_path, env)
        wait_for("root-ready")
        assert job.members() == [pid]
        (tmp_path / "go").touch()
        wait_for("proof.json")
        proof = json.loads((tmp_path / "proof.json").read_text("utf8"))
        members = job.members()
        for member in members:
            handles.append(job.windows.OpenProcess(0x00100000, False, member))
        assert proof["rejected"] and not proof["overflow_executed"], proof
        assert proof["survivors"] and len(members) == job.accounting()["active"] == 8
        assert set(members) == set(proof["members"])
        if shutdown == "terminate":
            assert job.terminate()["active"] == 0
            assert job.members() == []
        print(json.dumps({"shutdown": shutdown, "active_limit": 8, **proof, "review_note": "未经人工抽验"}))
    finally:
        try:
            job.close()
            for handle in handles:
                assert job.windows.WaitForSingleObject(handle, 5000) == 0
        finally:
            for handle in handles:
                job.windows.CloseHandle(handle)


def test_windows_job_memory_and_cpu_limits_precede_launch():
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    with native.WindowsJob() as job:
        memory = job._query(9, native.ExtendedLimits())
        assert memory.basic.flags == 0x2208 and memory.job_memory == 1536 * 1024 * 1024
        cpu = job._query(15, native.CpuRate())
        assert cpu.flags == 5 and cpu.rate == 2500
        assert job.accounting()["active"] == 0


@pytest.mark.parametrize("field", ["job_memory", "cpu_flags", "cpu_rate"])
def test_windows_job_resource_readback_failure_closes_job(monkeypatch, field):
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    query, close = native.WindowsJob._query, native.WindowsJob.close
    closed = []
    def mismatch(self, kind, value):
        actual = query(self, kind, value)
        if kind == 9 and field == "job_memory":
            actual.job_memory ^= 1
        if kind == 15 and field.startswith("cpu_"):
            name = field.removeprefix("cpu_")
            setattr(actual, name, getattr(actual, name) ^ 1)
        return actual
    def observed(self):
        close(self)
        closed.append(self.handle)
    monkeypatch.setattr(native.WindowsJob, "_query", mismatch)
    monkeypatch.setattr(native.WindowsJob, "close", observed)
    with pytest.raises(RuntimeError, match="limits differ"):
        with native.WindowsJob():
            pass
    assert closed == [None]


def test_windows_job_aggregate_memory_rejects_commit_and_reuses_released_capacity(tmp_path, monkeypatch):
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    monkeypatch.setattr(native, "MAX_JOB_MEMORY", 64 * 1024 * 1024, raising=False)
    program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
    driver = r'''
import ctypes as c, json, os, subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[1])
api = c.WinDLL('kernel32', use_last_error=True)
api.VirtualAlloc.restype = c.c_void_p
api.VirtualAlloc.argtypes = [c.c_void_p, c.c_size_t, c.c_ulong, c.c_ulong]
api.VirtualFree.argtypes = [c.c_void_p, c.c_size_t, c.c_ulong]
def wait(name):
    until = time.monotonic()+20
    while not (root/name).exists():
        if time.monotonic()>until: raise TimeoutError(name)
        time.sleep(.02)
def publish(name, data):
    pending = root/(name+'.tmp')
    pending.write_text(json.dumps(data))
    pending.replace(root/name)
allocation = api.VirtualAlloc(None, 32*1024*1024, 0x3000, 4)
if len(sys.argv)>2:
    publish('child-first.json', {'allocated':bool(allocation), 'error':c.get_last_error()})
    wait('retry')
    if allocation: api.VirtualFree(allocation, 0, 0x8000)
    replacement = api.VirtualAlloc(None, 32*1024*1024, 0x3000, 4)
    publish('child-retry.json', {'allocated':bool(replacement)})
else:
    child = subprocess.Popen([sys.executable,'-I','-S','-B',__file__,str(root),'child'], creationflags=subprocess.CREATE_NO_WINDOW)
    wait('child-first.json')
    first = json.loads((root/'child-first.json').read_text())
    wait('release-root')
    released = bool(api.VirtualFree(allocation, 0, 0x8000)) if allocation else False
    (root/'retry').touch()
    wait('child-retry.json')
    second = json.loads((root/'child-retry.json').read_text())
    proof = {'root_allocated':bool(allocation), 'released':released, 'child_first':first,
             'child_retry':second, 'child_alive':child.poll() is None, 'members':[os.getpid(),child.pid]}
    (root/'proof.tmp').write_text(json.dumps(proof))
    (root/'proof.tmp').replace(root/'proof.json')
time.sleep(60)
'''
    script = tmp_path/"memory-fixture.py"
    script.write_text(driver, "utf8")
    env = {k:os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if k in os.environ}
    with native.WindowsJob() as job:
        class Memory(native.c.Structure):
            _fields_ = [("size", native.w.DWORD), ("faults", native.w.DWORD), ("counts", native.c.c_size_t*9)]
        get_memory = job.api.K32GetProcessMemoryInfo
        get_memory.argtypes = [native.w.HANDLE, native.c.POINTER(Memory), native.w.DWORD]
        get_memory.restype = native.w.BOOL
        def committed():
            values = {}
            for pid in job.members():
                handle = job.windows.OpenProcess(0x1000, False, pid)
                try:
                    value = Memory()
                    value.size = native.c.sizeof(value)
                    assert get_memory(handle, native.c.byref(value), value.size)
                    values[pid] = value.counts[8]  # PROCESS_MEMORY_COUNTERS_EX.PrivateUsage
                finally:
                    job.windows.CloseHandle(handle)
            assert job._query(9, native.ExtendedLimits()).job_memory == 64*1024*1024
            return values
        def ready(name):
            until = time.monotonic()+30
            while not (tmp_path/name).exists():
                assert time.monotonic()<until and job.accounting()["active"]>0
                time.sleep(.02)
        root_pid = job.start({"job_id":job.job_id,"state":"REGISTERED","attempt_id":str(uuid4())},
                  [program,"-I","-S","-B",script,tmp_path],tmp_path,env)
        ready("child-first.json")
        first_commit = committed()
        assert first_commit[root_pid] >= 32*1024*1024
        assert 32*1024*1024 <= sum(first_commit.values()) <= 64*1024*1024
        (tmp_path/"release-root").touch()
        ready("proof.json")
        proof = json.loads((tmp_path/"proof.json").read_text())
        assert proof["root_allocated"] and proof["released"] and proof["child_alive"], proof
        assert not proof["child_first"]["allocated"] and proof["child_retry"]["allocated"], proof
        assert set(job.members()) == set(proof["members"])
        peak = job._query(9, native.ExtendedLimits()).peak_job
        second_commit = committed()
        assert second_commit[proof["members"][1]] >= 32*1024*1024
        assert 32*1024*1024 <= sum(second_commit.values()) <= 64*1024*1024
        assert peak >= max(sum(first_commit.values()), sum(second_commit.values()))
        assert job.terminate()["active"] == 0
        print(json.dumps({"memory_limit":64*1024*1024,"reported_peak":peak,
                          "actual_commit_before_release":first_commit,"actual_commit_after_reuse":second_commit,
                          **proof,"review_note":"未经人工抽验"}))


def test_windows_job_cpu_hard_cap_reduces_actual_accounted_cpu(tmp_path, monkeypatch):
    from adapters.executors.deerflow import windows_job as native
    if os.name != "nt":
        with pytest.raises(NotImplementedError):
            native.WindowsJob()
        return
    program = Path(sys._base_executable).with_name("pythonw.exe").resolve(strict=True)
    env = {k:os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if k in os.environ}
    samples = []
    for rate in (10000, 1):
        monkeypatch.setattr(native, "CPU_RATE", rate, raising=False)
        marker = tmp_path/str(rate)
        code = "open("+repr(str(marker))+",'w').close()\nwhile True: pass"
        with native.WindowsJob() as job:
            job.start({"job_id":job.job_id,"state":"REGISTERED","attempt_id":str(uuid4())},
                      [program,"-I","-S","-B","-c",code],tmp_path,env)
            until = time.monotonic()+40
            while not marker.exists():
                assert time.monotonic()<until and job.accounting()["active"]>0
                time.sleep(.02)
            before = sum(job._query(1,native.Accounting()).times[:2])
            started = time.monotonic()
            time.sleep(4)
            cpu = (sum(job._query(1,native.Accounting()).times[:2])-before)/10000000
            samples.append({"rate":rate,"cpu_seconds":cpu,"wall_seconds":time.monotonic()-started})
            assert job.terminate()["active"] == 0
    assert samples[0]["cpu_seconds"] > .05
    assert samples[1]["cpu_seconds"] < samples[0]["cpu_seconds"]*.5 + .032, samples
    print(json.dumps({"cpu_samples":samples,"review_note":"未经人工抽验"}))
