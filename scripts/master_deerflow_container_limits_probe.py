"""Measure the fixed DeerFlow container's Linux isolation with synthetic probes only."""

import ctypes
import json
from pathlib import Path
import re
import sys
from time import monotonic
from uuid import uuid4

from master_deerflow_container_probe import (
    FILES,
    HOST_PYTHON,
    IMAGE_ID,
    ROOT,
    ContainerRuntime,
    ContainerRuntimeError,
    DockerCLI,
    image_profile,
    ready,
    require,
    save_json,
    sha256,
    verify_absence,
)
from adapters.executors.deerflow.container_profile import _SYSTEM_PATHS


_PYTHON = "/opt/backend/.venv/bin/python"
_LIMIT_SECONDS = 360
_CLEANUP_RESERVE = 70
# Reserve the full 1536 MiB cgroup plus 1 GiB of physical host headroom.
_WINDOWS_MEMORY_REQUIRED = (1536 + 1024) * 1024 * 1024
_LINUX_SIGKILL_STATUS = -9
_SYSTEM_MOUNTS = sorted(set().union(*_SYSTEM_PATHS.values()))

_COMMON = r"""
import errno
import json
import os
from pathlib import Path
import signal
import time

CG = Path("/sys/fs/cgroup")
WORK = Path("/work")
MIB = 1024 * 1024
MEMORY = 1536 * MIB
PID_LIMIT = 128
WORK_BYTES = 256 * MIB
WORK_INODES = 8192

def demand(condition, message):
    if not condition:
        raise RuntimeError(message)

def emit(**result):
    print(json.dumps(result, sort_keys=True), flush=True)

def read(name):
    return (CG / name).read_text().strip()

def counters(name):
    return {key: int(value) for key, value in (line.split() for line in read(name).splitlines())}

def limit_values():
    demand(Path("/proc/self/cgroup").read_text().strip() == "0::/", "Expected a private cgroup v2 namespace")
    cpu = list(map(int, read("cpu.max").split()))
    memory, swap, pids = (int(read(name)) for name in ("memory.max", "memory.swap.max", "pids.max"))
    demand(len(cpu) == 2 and cpu[0] == cpu[1] > 0, "Expected a one-CPU quota")
    demand((memory, swap, pids) == (MEMORY, 0, PID_LIMIT), "Unexpected memory, swap, or PID limit")
    return {"cpu_max": cpu, "memory_max": memory, "memory_swap_max": swap, "pids_max": pids}

def reap(children, until):
    pending, statuses = set(children), {}
    for kill in (False, True):
        if kill:
            for pid in pending:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            until = time.monotonic() + 1
        while pending:
            for pid in tuple(pending):
                waited, status = os.waitpid(pid, os.WNOHANG)
                if waited:
                    pending.remove(pid)
                    statuses[pid] = os.waitstatus_to_exitcode(status)
            if not pending:
                return statuses, kill
            if time.monotonic() >= until:
                break
            time.sleep(0.01)
    raise RuntimeError("Probe child reap remained unconfirmed")
"""

_READ_ONLY = r"""
try:
    fd = os.open("/opt/ceo/deerflow-config.json", os.O_WRONLY | os.O_CLOEXEC)
except OSError as error:
    ro_errno = errno.errorcode[error.errno]
    demand(error.errno in (errno.EACCES, errno.EROFS), "Fixed image config is not permission protected")
else:
    os.close(fd)
    raise RuntimeError("Fixed image config opened for write")
try:
    fd = os.open("/tmp/ceo-agent-readonly-probe", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
except OSError as error:
    root_errno = errno.errorcode[error.errno]
    demand(error.errno == errno.EROFS, "The root filesystem did not return EROFS in /tmp")
else:
    os.close(fd)
    os.unlink("/tmp/ceo-agent-readonly-probe")
    raise RuntimeError("The root filesystem accepted an unapproved /tmp write")
"""

_OS_NETWORK = r"""
import resource
import socket
import subprocess
import sys

fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
identity = {key: fields[key].strip() for key in ("Uid", "Gid", "CapEff", "NoNewPrivs", "Seccomp")}
demand(all(identity[key].split() == ["65532"] * 4 for key in ("Uid", "Gid")), "Unexpected Linux UID or GID")
demand(int(identity["CapEff"], 16) == 0 and identity["NoNewPrivs"] == "1" and identity["Seccomp"] == "2",
       "Missing capability, no-new-privileges, or seccomp enforcement")
core = resource.getrlimit(resource.RLIMIT_CORE)
demand(core == (0, 0), "Core dumps remain enabled")

""" + _READ_ONLY + r"""
demand(not any(os.path.lexists(path) for path in ("/run/docker.sock", "/var/run/docker.sock")),
       "Docker socket is present")

mounts = {}
for line in Path("/proc/self/mountinfo").read_text().splitlines():
    left, right = line.split(" - ", 1)
    fields = left.split()
    mounts[fields[4]] = {"filesystem": right.split()[0], "options": fields[5].split(",")}
required = {"/", "/proc", "/dev", "/dev/pts", "/sys", "/sys/fs/cgroup", "/work"}
allowed = required | {"/dev/mqueue", "/dev/shm", "/etc/hostname", "/etc/hosts", "/etc/resolv.conf"} | set(SYSTEM_MOUNTS)
demand(required <= set(mounts) <= allowed, "Unexpected Linux mount targets")
demand("ro" in mounts["/"]["options"]
       and mounts["/sys/fs/cgroup"]["filesystem"] == "cgroup2"
       and mounts["/work"]["filesystem"] == "tmpfs"
       and {"rw", "nosuid", "nodev", "noexec"} <= set(mounts["/work"]["options"]),
       "Unexpected root, cgroup, or work mount")
limits = limit_values()

interfaces = sorted(name for _, name in socket.if_nameindex())
demand(interfaces == ["lo"], "Network namespace has a non-loopback interface")
routes = {}
unreachable = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN}
for label, family, kind, host in (
    ("ipv4_tcp", socket.AF_INET, socket.SOCK_STREAM, "192.0.2.1"),
    ("ipv6_tcp", socket.AF_INET6, socket.SOCK_STREAM, "2001:db8::1"),
    ("ipv4_udp", socket.AF_INET, socket.SOCK_DGRAM, "192.0.2.1"),
):
    try:
        with socket.socket(family, kind) as connection:
            connection.settimeout(1)
            connection.connect((host, 443))
    except OSError as error:
        disabled_v6 = family == socket.AF_INET6 and error.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT)
        demand(error.errno in unreachable or disabled_v6, f"{label} did not demonstrate a blocked route")
        routes[label] = {"errno": errno.errorcode[error.errno],
                         "outcome": "stack_unavailable" if disabled_v6 else "no_route"}
    else:
        raise RuntimeError(f"{label} unexpectedly found a route")

dns_code = (
    "import socket\n"
    "try:\n"
    "    socket.getaddrinfo('deerflow-resource-probe.invalid', None)\n"
    "except socket.gaierror:\n"
    "    raise SystemExit(41) from None\n"
)
start = time.monotonic()
dns = subprocess.Popen([sys.executable, "-B", "-c", dns_code],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    rc = dns.wait(timeout=max(0, start + 2 - time.monotonic()))
except subprocess.TimeoutExpired:
    elapsed = time.monotonic() - start
    dns.kill()
    dns.wait(timeout=1)
    dns_outcome = "absolute_deadline"
else:
    elapsed = time.monotonic() - start
    demand(rc == 41 and elapsed <= 2, "DNS did not fail within its absolute deadline")
    dns_outcome = "bounded_resolution_failure"
emit(identity=identity, core_limit=core, root_config_write_errno=ro_errno, root_tmp_write_errno=root_errno,
     docker_socket_present=False,
     mounts=mounts, limits=limits, interfaces=interfaces, routes=routes,
     dns={"outcome": dns_outcome, "elapsed_seconds": elapsed, "deadline_seconds": 2})
"""

_CPU = r"""
limits = limit_values()
before = counters("cpu.stat")
children = []
end = time.monotonic() + 3.5
try:
    for _ in range(2):
        pid = os.fork()
        if pid == 0:
            while time.monotonic() < end:
                pass
            os._exit(0)
        children.append(pid)
finally:
    statuses, killed = reap(children, end + 2)
after = counters("cpu.stat")
delta = {key: after[key] - before[key] for key in ("usage_usec", "nr_throttled", "throttled_usec")}
demand(not killed and len(statuses) == 2 and set(statuses.values()) == {0}, "CPU probe workers did not exit cleanly")
demand(delta["nr_throttled"] > 0 and delta["throttled_usec"] > 0, "CPU cgroup throttling was not observed")
emit(cpu_max=limits["cpu_max"], available_cpu_count=len(os.sched_getaffinity(0)), duration_seconds=3.5,
     workers_reaped=len(statuses), counters_delta=delta)
"""

_PIDS = r"""
limit = limit_values()["pids_max"]
before = counters("pids.events")["max"]
initial = int(read("pids.current"))
demand(0 < initial < limit, "PID probe started without spare capacity")
children = []
reader, writer = os.pipe()
hit_limit = False
try:
    for _ in range(limit + 1):
        try:
            pid = os.fork()
        except OSError as error:
            if error.errno != errno.EAGAIN:
                raise
            hit_limit = True
            break
        if pid == 0:
            os.close(writer)
            signal.alarm(15)
            os.read(reader, 1)
            os._exit(0)
        children.append(pid)
    current = int(read("pids.current"))
    increase = counters("pids.events")["max"] - before
finally:
    os.close(writer)
    os.close(reader)
    statuses, killed = reap(children, time.monotonic() + 3)
demand(hit_limit and increase > 0 and current == limit, "No cgroup PID-limit EAGAIN at capacity")
demand(not killed and len(statuses) == len(children) and set(statuses.values()) == {0},
       "PID probe children did not exit cleanly")
emit(pids_max=limit, baseline=initial, at_eagain=current, errno="EAGAIN", pids_events_max_delta=increase,
     children_reaped=len(statuses))
"""

_DISK_COMMON = r"""
from tempfile import TemporaryDirectory

def work_space():
    info = os.statvfs(WORK)
    demand(info.f_blocks * info.f_frsize == WORK_BYTES and info.f_files == WORK_INODES,
           "Unexpected tmpfs byte or inode capacity")
    return {"free_bytes": info.f_bavail * info.f_frsize, "free_inodes": info.f_favail}

def memory_events():
    events = counters("memory.events")
    return {key: events[key] for key in ("oom", "oom_kill")}
"""

_BYTES = _DISK_COMMON + r"""
before = work_space()
memory_before = memory_events()
chunk = b"x" * MIB
written = 0
exhausted = False
with TemporaryDirectory(dir=WORK, prefix=".ceo-byte-probe-") as scratch:
    with (Path(scratch) / "blocks").open("xb", buffering=0) as target:
        while written <= WORK_BYTES:
            try:
                size = target.write(chunk)
            except OSError as error:
                if error.errno != errno.ENOSPC:
                    raise
                exhausted = True
                break
            demand(size > 0, "tmpfs byte probe made no progress")
            written += size
    full = work_space()
after = work_space()
memory_after = memory_events()
demand(exhausted and full["free_bytes"] == 0 and full["free_inodes"] > 0 and after["free_bytes"] > 0,
       "tmpfs did not demonstrate independent byte exhaustion and release")
demand(memory_before == memory_after, "tmpfs byte probe overlaps an OOM event")
emit(errno="ENOSPC", limit_bytes=WORK_BYTES, bytes_written=written, before=before, at_enospc=full,
     after_cleanup=after, memory_events_before=memory_before, memory_events_after=memory_after)
"""

_INODES = _DISK_COMMON + r"""
before = work_space()
memory_before = memory_events()
files = 0
exhausted = False
with TemporaryDirectory(dir=WORK, prefix=".ceo-inode-probe-") as scratch:
    directory = Path(scratch)
    for ordinal in range(WORK_INODES + 1):
        try:
            with (directory / str(ordinal)).open("xb"):
                pass
        except OSError as error:
            if error.errno != errno.ENOSPC:
                raise
            exhausted = True
            break
        files += 1
    full = work_space()
after = work_space()
memory_after = memory_events()
demand(exhausted and full["free_inodes"] == 0 and full["free_bytes"] > 0 and after["free_inodes"] > 0,
       "tmpfs did not demonstrate independent inode exhaustion and release")
demand(memory_before == memory_after, "tmpfs inode probe overlaps an OOM event")
emit(errno="ENOSPC", inode_limit=WORK_INODES, files_created=files, before=before, at_enospc=full,
     after_cleanup=after, memory_events_before=memory_before, memory_events_after=memory_after)
"""

_MEMORY = r"""
limit = limit_values()["memory_max"]
available = needed = None
try:
    current = int(read("memory.current"))
    needed = max(0, limit - current) + 256 * MIB
    available_line = next(line for line in Path("/proc/meminfo").read_text().splitlines()
                          if line.startswith("MemAvailable:"))
    key, kib, unit = available_line.split()
    if unit == "kB":
        available = int(kib) * 1024
except (OSError, StopIteration, ValueError):
    pass
if available is None or needed is None or available < needed:
    emit(outcome="not_measured_vm_headroom", available_bytes=available, required_bytes=needed)
    raise SystemExit(0)

demand(read("memory.oom.group") == "0", "Memory probe requires individual-process OOM handling")
before = counters("memory.events")
pid = os.fork()
if pid == 0:
    try:
        Path("/proc/self/oom_score_adj").write_text("1000")
        # Positive bytes touch each allocated page. This is the only allocation worker.
        blocks = []
        chunk = 16 * MIB
        for _ in range(limit // chunk + 2):
            blocks.append(bytearray(b"x") * chunk)
    except (OSError, MemoryError):
        os._exit(42)
    os._exit(43)
statuses, forced = reap([pid], time.monotonic() + 15)
after = counters("memory.events")
delta = {key: after[key] - before[key] for key in ("max", "oom", "oom_kill")}
killed = not forced and statuses[pid] == -signal.SIGKILL
outcome = ("measured_cgroup_oom_kill" if killed and all(value > 0 for value in delta.values())
           else "unconfirmed_oom")
emit(outcome=outcome, limit_bytes=limit, child_status=statuses[pid], probe_forced_kill=forced,
     memory_events_delta=delta, vm_available_bytes=available)
"""

_PHASES = (
    ("os-network", "SYSTEM_MOUNTS = " + repr(_SYSTEM_MOUNTS) + "\n" + _OS_NETWORK),
    ("cpu", _CPU),
    ("pids", _PIDS),
    ("disk-bytes", _BYTES),
    ("disk-inodes", _INODES),
    ("memory", _MEMORY),
)
_EXIT_FORMAT = (
    '{"id":{{json .Id}},"status":{{json .State.Status}},'
    '"exit_code":{{json .State.ExitCode}},"oom_killed":{{json .State.OOMKilled}}}'
)


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _windows_physical_available():
    try:
        query = ctypes.WinDLL("kernel32.dll").GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
        query.restype = ctypes.c_int
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(status)
        if query(ctypes.byref(status)) and 0 < status.ullTotalPhys and status.ullAvailPhys <= status.ullTotalPhys:
            return status.ullAvailPhys
    except (AttributeError, OSError):
        pass
    return None


def _exit_receipt(runtime, cli, container_id):
    owned = runtime._ownership(container_id, container_id)
    if owned is None or owned[1]:
        return None
    receipt = None

    def validate(result):
        nonlocal receipt
        try:
            document = json.loads(result.stdout)
            require(result.returncode == 0 and document.get("id") == container_id
                    and document.get("status") == "exited" and type(document.get("exit_code")) is int
                    and type(document.get("oom_killed")) is bool, "Unverified memory container exit")
        except (ValueError, AttributeError):
            raise ContainerRuntimeError("Unverified memory container exit") from None
        receipt = document

    result = cli.run(("container", "inspect", container_id, "--format", _EXIT_FORMAT),
                     deadline=runtime.deadline, validate_output=validate)
    if result.error is not None or result.returncode != 0:
        return None
    return receipt


def _windows_memory_headroom():
    return {"windows_available_bytes": _windows_physical_available(),
            "windows_required_bytes": _WINDOWS_MEMORY_REQUIRED}


def _memory_dispatch_allowed(headroom):
    available = headroom["windows_available_bytes"]
    return available is not None and available >= headroom["windows_required_bytes"]


def _verified_child_oom(observation):
    delta = observation.get("memory_events_delta")
    return (observation.get("outcome") == "measured_cgroup_oom_kill"
            and type(observation.get("child_status")) is int
            and observation["child_status"] == _LINUX_SIGKILL_STATUS
            and observation.get("probe_forced_kill") is False and isinstance(delta, dict)
            and all(type(delta.get(key)) is int and delta[key] > 0 for key in ("max", "oom", "oom_kill")))


def _probe_phase(runtime, cli, container_id, name, code):
    headroom = {}
    if name == "memory":
        headroom = _windows_memory_headroom()
        if not _memory_dispatch_allowed(headroom):
            return {"outcome": "not_measured_windows_headroom", **headroom}

    require(runtime.start() == container_id, "Probe container identity changed")
    if name == "memory":
        # Ownership/profile inspection can take time. Refresh the host measurement before exec.
        headroom = _windows_memory_headroom()
        if not _memory_dispatch_allowed(headroom):
            return {"outcome": "not_measured_windows_headroom", **headroom}

    payload = (_COMMON + code).encode("utf-8")
    started = monotonic()
    result = cli.run(("exec", "-i", container_id, _PYTHON, "-B", "-"), input_data=payload,
                     deadline=min(runtime.deadline, started + 30))
    metadata = {"stdin_sha256": sha256(payload), "returncode": result.returncode,
                "cli_error": result.error, "elapsed_seconds": round(monotonic() - started, 3),
                **headroom}
    if name == "memory" and (result.returncode != 0 or result.error is not None):
        try:
            exit_receipt = _exit_receipt(runtime, cli, container_id)
        except (ContainerRuntimeError, OSError) as error:
            metadata["container_exit_error"] = type(error).__name__
        else:
            if exit_receipt is not None:
                metadata["container_exit"] = exit_receipt
        return {"outcome": "unconfirmed_oom", **metadata}

    require(result.error is None and result.returncode == 0, f"Fixed {name} payload failed")
    observation = json.loads(result.stdout)
    require(isinstance(observation, dict) and observation, f"Invalid {name} observation")
    if (name == "memory" and observation.get("outcome") != "not_measured_vm_headroom"
            and not _verified_child_oom(observation)):
        observation["outcome"] = "unconfirmed_oom"
    return {**observation, **metadata}


def run_limits_probe(name):
    require(sys.version_info[:3] == (3, 11, 7) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the pinned Python 3.11.7 host interpreter")
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name) is not None, "Invalid new evidence directory name")
    evidence = ROOT / "evidence/v2/kernel"
    require(evidence.is_dir() and evidence.resolve() == evidence, "Evidence root must stay inside the project")
    directory = evidence / name
    directory.mkdir(mode=0o700, exist_ok=False)

    started = monotonic()
    deadline = started + _LIMIT_SECONDS
    business_deadline = deadline - _CLEANUP_RESERVE
    attempt, instance, grant = (str(uuid4()) for _ in range(3))
    summary = {"status": "FAILED", "review_note": "未经人工抽验", "image_id": IMAGE_ID,
               "attempt_id": attempt, "instance_id": instance, "external_provider_requests": 0,
               "observations": {}, "unmeasured": ["host_output_hard_limit", "independent_kernel_watchdog"],
               "container_cleanup": "NOT_STARTED", "independent_full_id_absence": "UNVERIFIED"}
    runtime = container_id = None
    phase = "image"
    try:
        cli = DockerCLI(directory, timeout=30)
        profile = image_profile(cli, attempt, instance, business_deadline)
        runtime = ContainerRuntime(profile, directory, cli, deadline=business_deadline)
        phase = "create"
        container_id = runtime.create()
        summary["container_id"] = container_id
        phase = "start-and-readiness"
        require(runtime.start() == container_id, "Container start returned a different identity")
        runtime.install({"attempt_id": attempt, "instance_id": instance, "container_id": container_id,
                         "grant_id": grant, "prompt_sha256": sha256(b"Fixed resource isolation probe"),
                         "mode": "regional-sales-fixture", "files": FILES})
        readiness_runtime = ContainerRuntime(profile, directory, cli, deadline=min(business_deadline, monotonic() + 30))
        save_json(directory, "readiness.json", ready(readiness_runtime))

        for phase, code in _PHASES:
            observation = _probe_phase(runtime, cli, container_id, phase, code)
            summary["observations"][phase] = observation
            save_json(directory, phase + ".json", observation)
            if phase == "memory" and observation["outcome"] != "measured_cgroup_oom_kill":
                summary["unmeasured"].append("container_memory_oom")
                summary["status"] = "PARTIAL"
        if summary["status"] != "PARTIAL":
            summary["status"] = "RESOURCE_PROBE_PASSED"
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        if runtime is not None:
            summary["container_cleanup"] = "UNCONFIRMED"
            try:
                # Same persisted ledger. Shorter per-call waits preserve the cleanup reserve.
                cleanup_cli = DockerCLI(directory, timeout=8)
                ContainerRuntime(profile, directory, cleanup_cli, deadline=deadline).cleanup()
                if container_id is None:
                    container_id = runtime._known_id()
                require(container_id is not None, "Cleanup lacks a verified full container ID")
                summary["container_id"] = container_id
                verify_absence(cleanup_cli, container_id)
                summary["independent_full_id_absence"] = "VERIFIED"
                summary["container_cleanup"] = "REMOVAL_VERIFIED"
            except Exception as error:
                summary["cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
                summary["status"] = "FAILED"
        summary["elapsed_seconds"] = round(monotonic() - started, 3)
        if monotonic() > deadline:
            summary["deadline_exceeded"] = True
            summary["status"] = "FAILED"
        missing = [phase for phase, _ in _PHASES if phase not in summary["observations"]]
        summary["unmeasured"].extend(missing)
        save_json(directory, "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "RESOURCE_PROBE_PASSED" else 1


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2, "Expected exactly one new evidence directory name")
        result = run_limits_probe(sys.argv[1])
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "FAILED", "error": str(error), "review_note": "未经人工抽验"}),
              file=sys.stderr)
        result = 1
    raise SystemExit(result)
