"""A separate host process owns cleanup when a container Worker exits or expires."""

from dataclasses import asdict
import ctypes
from ctypes import wintypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, sleep, time

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.container_profile import ContainerProfile
from adapters.executors.deerflow.container_runtime import (
    ContainerRuntime, ContainerRuntimeError, DockerCLI, _quota_lock, _read_object, _write_new,
)

def _dsh_host_python():
    if os.name == "nt":
        # Workers deliberately omit USERPROFILE. Ask Windows for this user's profile.
        profile = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x28, None, 0, profile) != 0:  # CSIDL_PROFILE
            raise OSError("Could not locate the Windows profile for the DSH runtime")
        home = Path(profile.value)
    else:
        home = Path.home()
    return home / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"


HOST_PYTHON = _dsh_host_python()
_REASONS = {"success", "error", "upstream_timeout", "interrupted", "cancel", "gateway_crash", "checkpoint_replaced"}
_KEYS = {"profile", "container_id", "worker_pid", "worker_created", "deadline_utc", "deadline_monotonic"}
_CLEANUP_MARGIN = 35  # CLI waits: 4*5 + 7 for stop + 5*1 to reap; actual absence must meet the deadline.


class WatchdogArmError(ContainerRuntimeError):
    def __init__(self, message, *, process=None, receipt=None):
        super().__init__(message)
        self.process = process
        self.receipt = receipt


def _spec_hash(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _receipt_files(directory):
    files = [directory / "watchdog-receipt.json"]
    index = 1
    while files[-1].exists():
        if index > 100:
            raise ContainerRuntimeError("Watchdog recovery receipt limit reached")
        files.append(directory / f"watchdog-receipt-{index}.json")
        index += 1
    return files


def _validate_receipt(receipt, runtime, container_id, arm_id):
    keys = {"attempt_id", "instance_id", "container_id", "reason", "status", "container_absent",
            "process_cleanup_status", "monitor_error_type", "review_note", "arm_id",
            "cleanup_started_utc", "cleanup_elapsed_seconds", "absent_by_deadline"}
    if (not isinstance(receipt, dict) or set(receipt) not in (keys, keys | {"cleanup_error_type"})
            or receipt["attempt_id"] != runtime.profile.attempt_id
            or receipt["instance_id"] != runtime.profile.instance_id or receipt["container_id"] != container_id
            or receipt["arm_id"] != arm_id or receipt["review_note"] != "未经人工抽验"
            or receipt["reason"] not in _REASONS | {"worker_lost", "deadline", "monitor_error"}
            or receipt["status"] not in ("VERIFIED", "FAILED")
            or type(receipt["container_absent"]) is not bool or type(receipt["absent_by_deadline"]) is not bool
            or receipt["process_cleanup_status"] != ("CLEANED" if receipt["container_absent"] else "UNCONFIRMED")
            or (receipt["absent_by_deadline"] and not receipt["container_absent"])
            or (receipt["status"] == "VERIFIED" and (not receipt["container_absent"]
                 or not receipt["absent_by_deadline"] or receipt["monitor_error_type"] is not None
                 or "cleanup_error_type" in receipt))
            or any(type(receipt[key]) not in (float, int) or not math.isfinite(receipt[key]) or receipt[key] < 0
                   for key in ("cleanup_started_utc", "cleanup_elapsed_seconds"))):
        raise ContainerRuntimeError("Invalid or inconsistent watchdog receipt")
    return receipt


def _confirmed_absent(runtime, container_id):
    runtime._require_intent(cleanup=True)
    return (runtime._known_id() == container_id
            and runtime._ownership(container_id, container_id, cleanup=True) is None)


class ProcessHandle:
    """Hold a Windows process object, including creation time to reject PID reuse."""

    def __init__(self, pid, expected_created=None):
        if os.name != "nt":
            raise OSError("This host watchdog requires Windows")
        api = self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        api.OpenProcess.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.restype = wintypes.BOOL
        api.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        api.GetProcessTimes.restype = wintypes.BOOL
        api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        api.WaitForSingleObject.restype = wintypes.DWORD
        self.handle = api.OpenProcess(0x100000 | 0x1000, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            values = [wintypes.FILETIME() for _ in range(4)]
            if not api.GetProcessTimes(self.handle, *(ctypes.byref(value) for value in values)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.created = values[0].dwLowDateTime | (values[0].dwHighDateTime << 32)
            if expected_created is not None and self.created != expected_created:
                raise OSError("Worker process identity changed")
        except BaseException:
            self.close()
            raise

    def alive(self):
        result = self.api.WaitForSingleObject(self.handle, 0)
        if result == 258:
            return True
        if result == 0:
            return False
        raise OSError("Worker process state could not be confirmed")

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


def validate_spec(spec):
    if not isinstance(spec, dict) or set(spec) != _KEYS:
        raise ValueError("Invalid watchdog specification")
    if (not isinstance(spec["container_id"], str) or not re.fullmatch(r"[a-f0-9]{64}", spec["container_id"])
            or type(spec["worker_pid"]) is not int or not 0 < spec["worker_pid"] < 2**32
            or type(spec["worker_created"]) is not int or not 0 < spec["worker_created"] < 2**64
            or any(type(spec[key]) not in (int, float) or not math.isfinite(spec[key]) or spec[key] <= 0
                   for key in ("deadline_utc", "deadline_monotonic"))):
        raise ValueError("Invalid watchdog identity or deadline")
    profile = spec["profile"]
    if (not isinstance(profile, dict) or set(profile) != {"image_id", "attempt_id", "instance_id", "image_env"}
            or not isinstance(profile["image_env"], list)):
        raise ValueError("Invalid watchdog profile")
    return ContainerProfile(**{**profile, "image_env": tuple(profile["image_env"])})


def make_spec(runtime, container_id, worker_pid, worker_created):
    runtime._require_intent(cleanup=True)
    intent = _read_object(runtime.directory / "creation-intent.json", "Invalid creation intent")
    utc = min(intent["deadline_utc"], time() + runtime.deadline - monotonic())
    spec = {"profile": {**asdict(runtime.profile), "image_env": list(runtime.profile.image_env)},
            "container_id": container_id, "worker_pid": worker_pid, "worker_created": worker_created,
            "deadline_utc": utc, "deadline_monotonic": min(runtime.deadline, monotonic() + utc - time())}
    validate_spec(spec)
    return spec


def monitor(runtime, container_id, alive, *, armed=None, arm_id=None):
    """No worker heartbeat is needed to enforce the original absolute deadline."""
    with _quota_lock(runtime.directory / "watchdog.lock"):
        files = _receipt_files(runtime.directory)
        receipt_path = files[-1]
        if len(files) > 1:
            try:
                previous = _validate_receipt(_read_object(files[-2], "Invalid previous watchdog receipt"),
                                             runtime, container_id, arm_id)
            except ContainerRuntimeError:
                pass
            else:
                if previous["status"] == "VERIFIED" and _confirmed_absent(runtime, container_id):
                    return previous
        reason, error = "monitor_error", None
        try:
            while True:
                if monotonic() >= runtime.deadline - _CLEANUP_MARGIN:
                    reason = "deadline"
                    break
                if not alive():
                    reason = "worker_lost"
                    break
                path = runtime.directory / "watchdog-stop.json"
                if path.exists():
                    request = _read_object(path, "Invalid watchdog stop request")
                    if (set(request) != {"container_id", "reason"} or request["container_id"] != container_id
                            or request["reason"] not in _REASONS):
                        raise ValueError("Invalid owned watchdog stop request")
                    reason = request["reason"]
                    break
                if len(files) > 1:
                    # A previous failed/unreadable receipt never prevents recovery cleanup.
                    reason = "monitor_error"
                    error = "PreviousMonitorReceipt"
                    break
                if armed is not None:
                    armed()
                    armed = None
                sleep(min(0.1, max(0, runtime.deadline - _CLEANUP_MARGIN - monotonic())))
        except Exception as exc:
            error = type(exc).__name__
        started = monotonic()
        receipt = {"attempt_id": runtime.profile.attempt_id, "instance_id": runtime.profile.instance_id,
                   "container_id": container_id, "reason": reason, "status": "FAILED" if error else "VERIFIED",
                   "container_absent": False, "process_cleanup_status": "UNCONFIRMED",
                   "monitor_error_type": error, "review_note": "未经人工抽验", "arm_id": arm_id,
                   "cleanup_started_utc": time(), "cleanup_elapsed_seconds": 0, "absent_by_deadline": False}
        try:
            runtime.cleanup()
        except Exception as exc:
            receipt.update(status="FAILED", cleanup_error_type=type(exc).__name__)
        else:
            receipt.update(container_absent=True, process_cleanup_status="CLEANED")
        receipt["cleanup_elapsed_seconds"] = monotonic() - started
        receipt["absent_by_deadline"] = receipt["container_absent"] and monotonic() <= runtime.deadline
        if not receipt["absent_by_deadline"]:
            receipt["status"] = "FAILED"
        _write_new(receipt_path, receipt)
        return receipt


def run(directory):
    if Path(directory).is_symlink() or Path(directory).parent.is_symlink():
        raise ValueError("Watchdog directory cannot be a link")
    directory = Path(directory).resolve()
    evidence = ROOT / "evidence/v2/kernel"
    if (not directory.is_dir() or not (directory.parent == evidence or (
            directory.name == "replacement" and directory.parent.parent == evidence))):
        raise ValueError("Watchdog requires one existing owned evidence directory")
    spec = _read_object(directory / "watchdog-spec.json", "Missing watchdog specification")
    profile = validate_spec(spec)
    deadline = min(spec["deadline_monotonic"], monotonic() + spec["deadline_utc"] - time())
    runtime = ContainerRuntime.reopen(profile, directory, deadline=deadline, deadline_utc=spec["deadline_utc"])
    runtime._require_intent(cleanup=True)
    intent = _read_object(directory / "creation-intent.json", "Invalid creation intent")
    if spec["deadline_utc"] > intent["deadline_utc"] or runtime._known_id() != spec["container_id"]:
        raise ValueError("Watchdog differs from its original container intent")
    try:
        worker = ProcessHandle(spec["worker_pid"], spec["worker_created"])
    except OSError:
        # A worker can exit between launching this process and opening its handle.
        def unknown():
            raise OSError("Worker identity could not be opened")
        return monitor(runtime, spec["container_id"], unknown, arm_id=_spec_hash(spec))
    try:
        def armed():
            _write_new(directory / "watchdog-ready.json", {"watchdog_pid": os.getpid(), **spec})
        return monitor(runtime, spec["container_id"], worker.alive, armed=armed, arm_id=_spec_hash(spec))
    finally:
        worker.close()


def arm(runtime, container_id):
    """Arm cleanup before starting the container; after this, use request_cleanup."""
    runtime._require_intent()
    if runtime._known_id() != container_id:
        raise ValueError("Watchdog container differs from the owned full ID")
    if runtime.deadline - monotonic() <= _CLEANUP_MARGIN + 5:
        raise ContainerRuntimeError("Insufficient time to arm a watchdog and reserve bounded cleanup")
    parent = ProcessHandle(os.getpid())
    try:
        spec = make_spec(runtime, container_id, os.getpid(), parent.created)
    finally:
        parent.close()
    _write_new(runtime.directory / "watchdog-spec.json", spec)
    try:
        process = subprocess.Popen([str(HOST_PYTHON), "-B", str(Path(__file__).resolve()), str(runtime.directory)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"), "PYTHONDONTWRITEBYTECODE": "1"},
            creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError as exc:
        # No watchdog process exists; taking its lock makes this the sole cleanup writer.
        receipt = monitor(runtime, container_id, lambda: False, arm_id=_spec_hash(spec))
        raise WatchdogArmError("Watchdog process was not created", receipt=receipt) from exc
    end = min(runtime.deadline, monotonic() + 5)
    ready = runtime.directory / "watchdog-ready.json"
    while monotonic() < end and process.poll() is None:
        if ready.exists():
            try:
                acknowledgment = _read_object(ready, "Invalid watchdog acknowledgment")
            except ContainerRuntimeError:
                break
            if acknowledgment != {"watchdog_pid": process.pid, **spec}:
                break
            if process.poll() is None and monotonic() < runtime.deadline - _CLEANUP_MARGIN:
                return process
            break
        sleep(0.05)
    receipt = None
    try:
        receipt = request_cleanup(runtime, container_id, "error", timeout=40)
    except (OSError, ContainerRuntimeError):
        pass
    if process.poll() is not None and receipt is None:
        # A confirmed exited monitor cannot race this lock-protected takeover.
        receipt = monitor(runtime, container_id, lambda: False, arm_id=_spec_hash(spec))
    raise WatchdogArmError("Independent watchdog did not acknowledge ownership", process=process, receipt=receipt)


def request_cleanup(runtime, container_id, reason, *, timeout=30):
    if reason not in _REASONS or runtime._known_id() != container_id or not 0 < timeout <= 60:
        raise ValueError("Invalid owned cleanup request")
    path = runtime.directory / "watchdog-stop.json"
    request = {"container_id": container_id, "reason": reason}
    spec = _read_object(runtime.directory / "watchdog-spec.json", "Missing watchdog specification")
    validate_spec(spec)
    arm_id = _spec_hash(spec)
    try:
        _write_new(path, request)
    except FileExistsError:
        if _read_object(path, "Invalid previous cleanup request") != request:
            raise ContainerRuntimeError("Different cleanup request already exists") from None
    end = monotonic() + timeout
    while monotonic() < end:
        files = _receipt_files(runtime.directory)
        if len(files) > 1:
            receipt = _read_object(files[-2], "Invalid watchdog receipt")
            return _validate_receipt(receipt, runtime, container_id, arm_id)
        sleep(0.1)
    raise ContainerRuntimeError("Watchdog cleanup did not return a receipt")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Expected one owned evidence directory")
    result = run(sys.argv[1])
    raise SystemExit(0 if result["status"] == "VERIFIED" else 1)
