"""Own one Windows gateway process and its descendants in an unnamed non-breakaway job."""
import ctypes as c
from ctypes import wintypes as w
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
from threading import Event, RLock, Thread
import time
from uuid import uuid4
from urllib.parse import urlsplit

from packages.contracts.v2 import WorkOrder
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from adapters.executors.deerflow.output_writer import thread_outputs
from adapters.executors.deerflow.lifecycle_observer import reclaim_empty_scratch


class BasicLimits(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t), ("active_limit", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io_counters", c.c_uint64 * 6),
                ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
                ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


class Accounting(c.Structure):
    _fields_ = [("times", c.c_int64 * 4), ("page_faults", w.DWORD), ("total", w.DWORD),
                ("active", w.DWORD), ("terminated", w.DWORD)]


class CpuRate(c.Structure):
    _fields_ = [("flags", w.DWORD), ("rate", w.DWORD)]


KILL_ON_JOB_CLOSE = 0x2000
ACTIVE_PROCESS = 0x0008
JOB_MEMORY = 0x0200
# The dedicated gateway's measured six-process workload leaves two slots for tool children.
MAX_ACTIVE_PROCESSES = 8
# Local profile: measured gateway peak is about 870 MiB of committed memory.
MAX_JOB_MEMORY = 1536 * 1024 * 1024
CPU_RATE = 2500  # 25%, in hundredths of a percent; ENABLE | HARD_CAP below.
# Covers the existing 300-second Run with startup and shutdown allowance.
MAX_JOB_SECONDS = 360
CREATE_SUSPENDED = 0x0004


class WindowsJob:
    def __init__(self):
        if os.name != "nt":
            raise NotImplementedError("dedicated process supervision requires Windows Job Objects")
        import _winapi

        self.windows = _winapi
        self.api = c.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": (w.HANDLE, [c.c_void_p, w.LPCWSTR]),
            "SetInformationJobObject": (w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]),
            "QueryInformationJobObject": (w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p]),
            "AssignProcessToJobObject": (w.BOOL, [w.HANDLE, w.HANDLE]),
            "ResumeThread": (w.DWORD, [w.HANDLE]),
            "TerminateJobObject": (w.BOOL, [w.HANDLE, w.UINT]),
        }
        for name, (result, args) in signatures.items():
            func = getattr(self.api, name)
            func.restype, func.argtypes = result, args
        self.job_id = str(uuid4())
        self.root_pid = None
        self._lock = RLock()
        self._stop = Event()
        self._watchdog = None
        self.deadline_observation = None
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        try:
            limits = ExtendedLimits()
            limits.basic.flags = KILL_ON_JOB_CLOSE | ACTIVE_PROCESS | JOB_MEMORY
            limits.basic.active_limit = MAX_ACTIVE_PROCESSES
            limits.job_memory = MAX_JOB_MEMORY
            if not self.api.SetInformationJobObject(self.handle, 9, c.byref(limits), c.sizeof(limits)):
                raise c.WinError(c.get_last_error())
            actual = self._query(9, ExtendedLimits())
            if (actual.basic.flags != limits.basic.flags or actual.basic.active_limit != limits.basic.active_limit
                    or actual.job_memory != limits.job_memory):
                raise RuntimeError("job limits differ from the dedicated process profile")
            cpu = CpuRate(5, CPU_RATE)
            if not self.api.SetInformationJobObject(self.handle, 15, c.byref(cpu), c.sizeof(cpu)):
                raise c.WinError(c.get_last_error())
            actual_cpu = self._query(15, CpuRate())
            if actual_cpu.flags != cpu.flags or actual_cpu.rate != cpu.rate:
                raise RuntimeError("CPU limits differ from the dedicated process profile")
        except BaseException:
            self.close()
            raise

    def _query(self, kind, value):
        with self._lock:
            if not self.handle:
                raise ValueError("job is closed")
            if not self.api.QueryInformationJobObject(self.handle, kind, c.byref(value), c.sizeof(value), None):
                raise c.WinError(c.get_last_error())
        return value

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with self._lock:
            self._stop.set()
            if self.handle:
                self.windows.CloseHandle(self.handle)
                self.handle = None
        # Never join while holding the handle lock needed by the deadline thread.
        if self._watchdog is not None and self._watchdog.ident is not None:
            self._watchdog.join()

    def _watch_deadline(self, seconds, deadline):
        if self._stop.wait(max(0, deadline - time.monotonic())):
            return
        with self._lock:
            if self._stop.is_set() or not self.handle:
                return
            try:
                before = self.accounting()["active"]
                if not before:
                    return
                self.deadline_observation = {"reason": "wall_clock", "limit_seconds": seconds,
                                             "active_before": before, **self.terminate()}
            except (OSError, ValueError, TimeoutError) as exc:
                self.deadline_observation = {"reason": "wall_clock", "limit_seconds": seconds,
                                             "error": type(exc).__name__}
                # Last-handle closure still requests termination; it is not proof of zero members.
                self.windows.CloseHandle(self.handle)
                self.handle = None

    def start(self, registration, argv, cwd, env):
        """Assign only the suspended process created here, before its first user instruction."""
        with self._lock:
            if (not self.handle or self._stop.is_set() or self.root_pid is not None
                    or registration.get("job_id") != self.job_id or registration.get("state") != "REGISTERED"
                    or not registration.get("attempt_id")):
                raise ValueError("a new job and its registered Kernel owner are required")
            program = Path(argv[0]).resolve(strict=True)
            command = subprocess.list2cmdline([str(program), *(str(a) for a in argv[1:])])
            process, thread, pid, _ = self.windows.CreateProcess(str(program), command, None, None, False,
                CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW, env, str(cwd), subprocess.STARTUPINFO())
            try:
                if not self.api.AssignProcessToJobObject(self.handle, process):
                    raise c.WinError(c.get_last_error())
                self.root_pid = pid
                deadline = time.monotonic() + MAX_JOB_SECONDS
                self._watchdog = Thread(target=self._watch_deadline, args=(MAX_JOB_SECONDS, deadline), daemon=True)
                self._watchdog.start()
                if self.api.ResumeThread(thread) == 0xffffffff:
                    raise c.WinError(c.get_last_error())
            except BaseException:
                self._stop.set()
                self.windows.TerminateProcess(process, 1)
                self.windows.WaitForSingleObject(process, 5000)
                raise
            finally:
                self.windows.CloseHandle(thread)
                self.windows.CloseHandle(process)
        return pid

    def accounting(self):
        stats = self._query(1, Accounting())
        return {"active": stats.active, "total": stats.total}

    def members(self):
        capacity = 16
        while True:
            array = c.create_string_buffer(8 + capacity * c.sizeof(c.c_size_t))
            try:
                self._query(3, array)
            except OSError as exc:
                if exc.winerror != 234:  # ERROR_MORE_DATA
                    raise
                capacity *= 2
                continue
            count = w.DWORD.from_buffer(array, 4).value
            return list((c.c_size_t * count).from_buffer(array, 8))

    def terminate(self, timeout=10):
        with self._lock:
            if not self.handle or self.root_pid is None:
                raise ValueError("no owned gateway process was launched")
            if not self.api.TerminateJobObject(self.handle, 1):
                raise c.WinError(c.get_last_error())
            deadline = time.monotonic() + timeout
            while True:
                stats = self.accounting()
                if stats["active"] == 0:
                    return stats
                if time.monotonic() >= deadline:
                    raise TimeoutError("owned job has not reached zero active processes")
                time.sleep(0.025)


class DedicatedGatewayJob:
    """Explicit single-Attempt alternative to a shared gateway. The owner supplies its local profile."""
    def __init__(self, kernel, order, model_name):
        url = urlsplit(str(kernel.base_url))
        if url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password:
            raise ValueError("dedicated gateway supervision requires a loopback Kernel")
        self.kernel = kernel
        self.order = WorkOrder.model_validate(order)
        self.model_name = model_name
        self.prefix = f"/api/v1/attempts/{self.order.attempt_id}/deerflow-job"
        self.fence = self.order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        self.job = WindowsJob()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.job.close()

    def _post(self, path, body):
        response = self.kernel.post(path, json={**self.fence, **body}, follow_redirects=False)
        response.raise_for_status()
        return response.json()

    def register(self):
        base = f"/api/v2/host/attempts/{self.order.attempt_id}"
        current = WorkOrder.model_validate(self._post(base + "/heartbeat", {"source_ref": "deerflow:dedicated-registration"}))
        grant = self._post(base + "/deerflow-dispatch", {"model_name": self.model_name})
        registration = self._post(self.prefix, {"job_id": self.job.job_id})
        if (grant.get("decision") != "ALLOW" or not grant.get("grant_id") or registration.get("grant_id") != grant["grant_id"]
                or registration.get("attempt_id") != str(current.attempt_id) or current.attempt_id != self.order.attempt_id):
            raise ValueError("dedicated gateway registration differs from the approved dispatch")
        return current, registration

    def start(self, backend, port_file, env=None, *, observe_resources=False):
        current, registration = self.register()
        self.port_file = Path(port_file).resolve()
        self.observe_resources = observe_resources
        self.final_proof = None
        if any(path.exists() for path in (self.port_file, self.port_file.with_suffix(".resources.json"),
                                          self.port_file.with_suffix(".stop"))):
            raise ValueError("Gateway requires an unused dedicated port and control files")
        launcher = Path(__file__).resolve().parents[3] / "scripts/master_deerflow_probe.py"
        prompt_digest = digest(dispatch_prompt(current.task_input, registration["grant_id"]))
        argv = [backend / ".venv/Scripts/python.exe", "-B", "-X", "utf8", launcher,
                "--serve-dedicated", self.port_file, current.attempt_id, self.model_name, prompt_digest,
                *current.task_input.get("deerflow_output_files", [])]
        if current.task_input.get("deerflow_output_limits"):
            snapshot = current.task_input["deerflow_context"]["snapshot"]
            if set(snapshot["declared_tools"]) != {"write_approved_file", "present_files", "deerflow.dedicated_windows_job"}:
                raise ValueError("Approved file output requires the dedicated two-tool worker")
            root = thread_outputs(Path(port_file).resolve().parent / "home", current.attempt_id)
            policy = {"attempt_id": current.attempt_id, "job_id": registration["job_id"], "grant_id": registration["grant_id"],
                      "files": snapshot["output_policy"], "root": str(root)}
            argv.extend(["--output-policy", canonical(policy)])
        if observe_resources:
            argv.append("--observe-resources")
        return self.job.start(registration, argv, backend, env)

    def observe(self, run_id):
        members = self.job.members()
        if self.job.root_pid not in members:
            raise ValueError("dedicated root process is absent from the owned job")
        return self._post(self.prefix + "/live", {**self.job.accounting(), "root_member": True,
            "root_pid": self.job.root_pid, "job_id": self.job.job_id, "run_id": run_id})

    def arm_deadline(self, run_id, limit_ms):
        return self._post(self.prefix + "/deadline", {"job_id": self.job.job_id, "run_id": run_id, "limit_ms": limit_ms})

    def expire_deadline(self, worker, run_id):
        self._post(self.prefix + "/deadline/expire", {"job_id": self.job.job_id, "run_id": run_id})
        return worker.poll(self.order, run_id)

    def finalize(self, worker, run_id, *, reason):
        owner = {"job_id": self.job.job_id, "run_id": run_id, "reason": reason}
        terminal = self._post(self.prefix + "/terminal", owner)
        if terminal["receipt"]:
            return terminal["receipt"]
        if self.final_proof:
            return self._post(self.prefix + "/finalize", self.final_proof)
        live = terminal["live"]
        port = int(self.port_file.read_text(encoding="ascii"))
        members = self.job.members()
        if live["root_pid"] != self.job.root_pid or worker.gateway.port != port or self.job.root_pid not in members:
            raise ValueError("live gateway and Kernel Job must match before graceful shutdown")
        previous = {}
        if self.observe_resources:
            limit = time.monotonic() + 6
            while True:
                try:
                    previous = worker.gateway._request("GET", "/api/ceo-agent/resource-state")
                except (OSError, RuntimeError, ValueError):
                    previous = {}
                    break
                if previous.get("binding_after") is not True or time.monotonic() >= limit:
                    break
                time.sleep(.05)
        self.port_file.with_suffix(".stop").touch(exist_ok=True)
        limit = time.monotonic() + 10
        while self.job.accounting()["active"] and time.monotonic() < limit:
            time.sleep(.05)
        graceful = self.job.accounting()["active"] == 0
        stats = self.job.accounting() if graceful else self.job.terminate()
        with socket.socket() as tcp:
            tcp.settimeout(5)
            port_closed = tcp.connect_ex(("127.0.0.1", port)) in (errno.ECONNREFUSED, 10061)
        if self.job.members() or stats["active"] or not port_closed:
            raise RuntimeError("dedicated Job members or gateway port remain active")
        lease = {"provider_shutdown": False, "runtime_observed": False, "owner_hash": None,
                 "was_bound": False, "binding_after": None}
        if self.observe_resources and graceful:
            try:
                post = json.loads(self.port_file.with_suffix(".resources.json").read_text(encoding="utf8"))
                if post["attempt_id"] == str(self.order.attempt_id) and post["pid"] in members:
                    lease = post["lease"]
            except (OSError, KeyError, ValueError):
                pass
        released = (previous.get("owner_hash") is not None and previous["owner_hash"] == lease["owner_hash"]
                    and previous.get("binding_after") is False and previous.get("was_bound") is True)
        scratch = reclaim_empty_scratch(self.port_file.parent / "home", str(self.order.attempt_id))
        self.final_proof = {**owner, "active_after": stats["active"], "total": stats["total"],
                            "port_closed": port_closed, "ephemeral": scratch, "lease": lease,
                            "released_before_shutdown": released}
        return self._post(self.prefix + "/finalize", self.final_proof)

    def cleanup(self, run_id):
        response = self.kernel.get(f"/api/v1/attempts/{self.order.attempt_id}", follow_redirects=False)
        response.raise_for_status()
        attempt = response.json()
        stopped = attempt.get("deerflow_cancellation", {})
        job = attempt.get("deerflow_job", {})
        if (attempt.get("host_identity") != self.fence["identity"] or attempt.get("lease_id") != self.fence["lease_id"]
                or attempt["status"] != "CANCELLED" or job.get("job_id") != self.job.job_id
                or job.get("state") not in ("OBSERVED", "CLOSED") or stopped.get("run_id") != run_id
                or attempt.get("deerflow_current_run_id", run_id) != run_id
                or stopped.get("gateway_status") not in ("interrupted", "success", "error", "timeout")):
            raise ValueError("a terminal cancellation of the observed dedicated Run is required")
        if job["state"] == "CLOSED":
            return job
        stats = self.job.terminate()
        return self._post(self.prefix + "/cleanup", {"job_id": self.job.job_id, "run_id": run_id,
                          "active_after": stats["active"], "total": stats["total"]})
