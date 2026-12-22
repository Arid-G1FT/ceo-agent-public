"""Run one real, offline loss-of-worker or live-worker deadline probe."""

from base64 import b64encode
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep, time
from uuid import uuid4

from master_deerflow_container_probe import (
    FILES,
    IMAGE_ID,
    ROOT,
    ContainerProfile,
    ContainerRuntime,
    DockerCLI,
    image_profile,
    ready,
    require,
    sha256,
    verify_absence,
)
from adapters.executors.deerflow import container_watchdog as watch
from adapters.executors.deerflow.container_runtime import _quota_lock, _read_object, _write_new


HOST_PYTHON = watch.HOST_PYTHON
_EVIDENCE = ROOT / "evidence/v2/kernel"
_CASES = {"worker_lost", "deadline"}
_CONTAINER_PYTHON = "/opt/backend/.venv/bin/python"
_CONTAINER_SECONDS = 90
_CLEANUP_RESERVE = 35
_PARENT_SECONDS = 140
_WORKER_OUTPUT_MAX = 64 * 1024
_WORKER_LOST_CODE = 23
_RECEIPT = "watchdog-receipt.json"

_METADATA = b"""
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys

path = Path("/opt/ceo/context-manifest.json")
with path.open("rb") as handle:
    manifest = handle.read(262145)
if not 0 < len(manifest) <= 262144:
    raise ValueError("Fixed context manifest exceeded its bound")
packages = {name: version(name) for name in ("deerflow-harness", "deerflow-extension-api", "uvicorn")}
print(json.dumps({"context_manifest_sha256": hashlib.sha256(manifest).hexdigest(),
                  "packages": packages, "sys_version": sys.version}), flush=True)
"""

_DESCENDANT = b"""
import json
from pathlib import Path
import subprocess
import sys

child = subprocess.Popen([sys.executable, "-B", "-c", "from time import sleep; sleep(120)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
fields = Path(f"/proc/{child.pid}/stat").read_text().rsplit(")", 1)[1].split()
if child.poll() is not None or len(fields) < 20 or fields[0] in ("Z", "X"):
    raise RuntimeError("Fixed sleep process was not live")
print(json.dumps({"pid": child.pid, "start_ticks": int(fields[19]), "sleep_seconds": 120}), flush=True)
"""


def _load(path):
    return _read_object(path, f"Invalid {path.name}")


def _path(name):
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name) is not None, "Invalid new evidence directory name")
    require(_EVIDENCE.is_dir() and _EVIDENCE.resolve() == _EVIDENCE, "Evidence root must stay inside the project")
    return _EVIDENCE / name


def _process_created(pid):
    handle = watch.ProcessHandle(pid)
    try:
        return handle.created
    finally:
        handle.close()


def _arm_result(runtime, container_id, directory):
    _write_new(directory / "arm-intent.json", {"container_id": container_id})
    try:
        process = watch.arm(runtime, container_id)
    except watch.WatchdogArmError as error:
        process, receipt = error.process, error.receipt
        _record_arm(directory, process, receipt, False)
        raise
    _record_arm(directory, process, None, True)


def _record_arm(directory, process, receipt, acknowledged):
    record = {"acknowledged": acknowledged, "spawned": process is not None, "receipt": receipt}
    if process is not None:
        record.update(pid=process.pid, exitcode=process.poll(), created=None)
        if record["exitcode"] is None:
            try:
                record["created"] = _process_created(process.pid)
            except OSError:
                record["exitcode"] = process.poll()
    _write_new(directory / "arm-result.json", record)
    return record


def _fixed_exec(runtime, cli, container_id, payload):
    require(runtime.start() == container_id, "Probe exec belongs to another container")
    result = cli.run(("exec", "-i", container_id, _CONTAINER_PYTHON, "-B", "-"),
                     input_data=payload, deadline=runtime.deadline)
    require(result.error is None and result.returncode == 0, "Fixed container probe exec failed")
    require(0 < len(result.stdout) <= 8192, "Fixed probe response exceeded its bound")
    document = json.loads(result.stdout)
    require(isinstance(document, dict), "Invalid fixed container probe response")
    return document


def _worker(case, directory):
    config = _load(directory / "probe-spec.json")
    require(config["case"] == case and config["parent_pid"] == os.getppid(),
            "Worker was not launched by the owned probe parent")
    parent_handle = watch.ProcessHandle(config["parent_pid"], config["parent_created"])
    try:
        require(parent_handle.alive(), "Probe parent must be alive")
    finally:
        parent_handle.close()

    phase = "image"
    try:
        deadline = min(config["deadline_monotonic"], monotonic() + config["deadline_utc"] - time())
        cli = DockerCLI(directory, timeout=5)
        profile = image_profile(cli, config["attempt_id"], config["instance_id"], deadline)
        _write_new(directory / "worker-profile.json", {**asdict(profile), "image_env": list(profile.image_env)})
        runtime = ContainerRuntime(profile, directory, cli, deadline=deadline, deadline_utc=config["deadline_utc"])
        phase = "create"
        container_id = runtime.create()
        phase = "arm"
        _arm_result(runtime, container_id, directory)

        setup = ContainerRuntime(profile, directory, cli, deadline=runtime.deadline - _CLEANUP_RESERVE - 1)
        phase = "start-install-ready"
        require(setup.start() == container_id, "Container start returned a different identity")
        setup.install({"attempt_id": profile.attempt_id, "instance_id": profile.instance_id,
                       "container_id": container_id, "grant_id": config["grant_id"],
                       "prompt_sha256": sha256(b"Fixed watchdog cleanup probe"),
                       "mode": "regional-sales-fixture", "files": FILES})
        _write_new(directory / "readiness.json", ready(setup))

        phase = "metadata"
        metadata = _fixed_exec(setup, cli, container_id, _METADATA)
        require(set(metadata) == {"context_manifest_sha256", "packages", "sys_version"}
                and re.fullmatch(r"[0-9a-f]{64}", metadata["context_manifest_sha256"]) is not None
                and set(metadata["packages"]) == {"deerflow-harness", "deerflow-extension-api", "uvicorn"}
                and all(isinstance(value, str) and 0 < len(value) <= 128 for value in metadata["packages"].values())
                and isinstance(metadata["sys_version"], str) and 0 < len(metadata["sys_version"]) <= 256,
                "Invalid fixed image metadata")
        _write_new(directory / "raw-metadata.json", metadata)

        phase = "descendant"
        _write_new(directory / "descendant-dispatch.json", {"container_id": container_id, "pid_namespace": "container"})
        descendant = _fixed_exec(setup, cli, container_id, _DESCENDANT)
        require(set(descendant) == {"pid", "start_ticks", "sleep_seconds"}
                and type(descendant["pid"]) is int and descendant["pid"] > 1
                and type(descendant["start_ticks"]) is int and descendant["start_ticks"] > 0
                and descendant["sleep_seconds"] == 120, "Invalid live sleep process observation")
        _write_new(directory / "descendant.json", {
            **descendant, "container_id": container_id, "observed_monotonic": monotonic(),
        })
        print(json.dumps({"case": case, "worker_pid": os.getpid(), "descendant_pid": descendant["pid"]}), flush=True)
        if case == "worker_lost":
            os._exit(_WORKER_LOST_CODE)

        phase = "wait-for-receipt-and-release"
        release = directory / "parent-release.json"
        while monotonic() < config["parent_end_monotonic"]:
            if (directory / _RECEIPT).is_file() and release.is_file():
                require(_load(release) == {"container_id": container_id, "worker_pid": os.getpid()},
                        "Worker release belongs to another probe")
                return 0
            sleep(0.05)
        raise TimeoutError("Worker did not receive the parent release after the watchdog receipt")
    except Exception as error:
        _write_new(directory / "worker-failure.json", {"phase": phase, "type": type(error).__name__, "message": str(error)})
        raise


class _WorkerCapture:
    def __init__(self, argv):
        self.argv = argv
        self.process = subprocess.Popen(
            argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, close_fds=True, shell=False, creationflags=subprocess.CREATE_NO_WINDOW,
            env={"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"), "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.buffers = {"stdout": bytearray(), "stderr": bytearray()}
        self.guard, self.overflow, self.read_error = Lock(), Event(), Event()
        self.threads = [
            Thread(target=self._drain, args=(getattr(self.process, name), output), daemon=True)
            for name, output in self.buffers.items()
        ]
    def start(self):
        for thread in self.threads:
            thread.start()

    def _drain(self, pipe, output):
        try:
            with pipe:
                while content := pipe.read(4096):
                    with self.guard:
                        remaining = _WORKER_OUTPUT_MAX - sum(map(len, self.buffers.values()))
                        output.extend(content[:remaining])
                        if len(content) > remaining:
                            self.overflow.set()
                            return
        except OSError:
            self.read_error.set()

    def stop_and_record(self, path, until):
        process = self.process
        kill_attempted = process.poll() is None
        stop_error = None
        if kill_attempted:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            except OSError as error:
                stop_error = type(error).__name__
            try:
                process.wait(timeout=max(0, min(2, until - monotonic())))
            except (OSError, subprocess.TimeoutExpired) as error:
                stop_error = type(error).__name__
        for thread in self.threads:
            if thread.ident is not None:
                thread.join(timeout=max(0, min(1, until - monotonic())))
        with self.guard:
            record = {
                "argv": self.argv, "worker_pid": process.pid, "exit_code": process.poll(),
                "parent_kill_attempted": kill_attempted, "stop_error": stop_error,
                "output_exceeded": self.overflow.is_set(), "pipe_read_error": self.read_error.is_set(),
                "pipe_drain_confirmed": all(thread.ident is not None and not thread.is_alive() for thread in self.threads),
                **{name + "_base64": b64encode(output).decode("ascii") for name, output in self.buffers.items()},
            }
        _write_new(path, record)
        return record


def _owned_runtime(directory, config, cli):
    persisted = _load(directory / "worker-profile.json")
    profile = ContainerProfile(**{**persisted, "image_env": tuple(persisted["image_env"])})
    require((profile.image_id, profile.attempt_id, profile.instance_id)
            == (IMAGE_ID, config["attempt_id"], config["instance_id"]), "Worker profile is foreign")
    return ContainerRuntime(profile, directory, cli, deadline=config["deadline_monotonic"])


def _capture_watchdog(arm_record):
    if arm_record is not None and arm_record["spawned"] and arm_record["created"] is not None:
        try:
            return watch.ProcessHandle(arm_record["pid"], arm_record["created"])
        except OSError:
            pass
    return None


def _prove_daemon_exit(directory, arm_record, daemon):
    if not (directory / "arm-intent.json").exists():
        return "NOT_DISPATCHED"
    if arm_record is not None:
        if not arm_record["spawned"]:
            return "NOT_SPAWNED"
        if arm_record["exitcode"] is not None or (daemon is not None and not daemon.alive()):
            return "SPAWNED_EXIT_CONFIRMED"
        return "SPAWNED_EXIT_UNCONFIRMED"
    return "SPAWN_UNCONFIRMED"


def _fallback(directory, config, process, arm_record, daemon, summary):
    if not (directory / "creation-intent.json").exists():
        return "NOT_NEEDED"
    if process is None or process.poll() is None:
        return "UNCONFIRMED_WORKER_EXIT"
    status = _prove_daemon_exit(directory, arm_record, daemon)
    if status not in {"NOT_DISPATCHED", "NOT_SPAWNED", "SPAWNED_EXIT_CONFIRMED"}:
        return status
    cleanup_cli = DockerCLI(directory, timeout=4)
    runtime = _owned_runtime(directory, config, cleanup_cli)
    with _quota_lock(directory / "watchdog.lock"):
        runtime.cleanup()
        container_id = runtime._known_id()
        require(container_id is not None, "Fallback cleanup has no verified full container ID")
        verify_absence(cleanup_cli, container_id)
    summary["container_id"] = container_id
    return "REMOVAL_VERIFIED_BY_PARENT"


def _verify_receipt(directory, config, runtime, process, observed, summary):
    spec = _load(directory / "watchdog-spec.json")
    require(watch.validate_spec(spec) == runtime.profile, "Watchdog profile does not match the worker")
    intent = _load(directory / "creation-intent.json")
    require(spec["worker_pid"] == process.pid and spec["worker_created"] == observed["worker_created"],
            "Watchdog watched a different Worker process")
    require(spec["deadline_monotonic"] <= config["deadline_monotonic"]
            and spec["deadline_utc"] <= intent["deadline_utc"] <= config["deadline_utc"],
            "Watchdog changed the authorized absolute deadline")
    container_id = runtime._known_id()
    require(container_id is not None and container_id == spec["container_id"], "Watchdog container is foreign")
    summary["container_id"] = container_id
    armed = _load(directory / "watchdog-ready.json")
    arm_record = _load(directory / "arm-result.json")
    require(arm_record["acknowledged"] is True and arm_record["spawned"] is True
            and armed == {"watchdog_pid": arm_record["pid"], **spec},
            "No acknowledgment from the exact watchdog process")
    descendant = _load(directory / "descendant.json")
    require(descendant["container_id"] == container_id and descendant["sleep_seconds"] == 120
            and descendant["observed_monotonic"] < observed["observed_monotonic"],
            "No live sleep descendant observation before the watchdog receipt")
    receipt = watch._validate_receipt(observed["receipt"], runtime, container_id, watch._spec_hash(spec))
    require(receipt["reason"] == config["case"] and receipt["status"] == "VERIFIED"
            and receipt["absent_by_deadline"] is True and receipt["container_absent"] is True,
            "Watchdog did not verify the expected cleanup cause before the original deadline")
    require(not (directory / "watchdog-stop.json").exists(), "Unexpected worker cleanup request")
    if config["case"] == "deadline":
        require(observed["worker_alive"] is True, "Worker was no longer alive at the deadline receipt")
    else:
        require(observed["worker_alive"] is False and observed["worker_exit_code"] == _WORKER_LOST_CODE,
                "Watchdog did not witness the Worker crash exit")
    summary["watchdog_receipt"] = receipt
    return container_id


def _run_parent(case, directory):
    directory.mkdir(mode=0o700, exist_ok=False)
    started = monotonic()
    parent_end = started + _PARENT_SECONDS
    config = {
        "case": case, "attempt_id": str(uuid4()), "instance_id": str(uuid4()), "grant_id": str(uuid4()),
        "parent_pid": os.getpid(), "parent_created": _process_created(os.getpid()),
        "deadline_monotonic": started + _CONTAINER_SECONDS, "deadline_utc": time() + _CONTAINER_SECONDS,
        "parent_end_monotonic": parent_end,
    }
    _write_new(directory / "probe-spec.json", config)
    summary = {"status": "FAILED", "case": case, "image_id": IMAGE_ID, "attempt_id": config["attempt_id"],
               "instance_id": config["instance_id"], "review_note": "未经人工抽验",
               "external_provider_requests": 0, "kernel_accounting": "UNMEASURED",
               "independent_full_id_absence": "UNVERIFIED", "fallback_cleanup": "NOT_STARTED"}
    args = [str(HOST_PYTHON), "-B", str(Path(__file__).resolve()), "--worker", case, directory.name]
    capture = process = arm_record = daemon = None
    phase = "launch"
    try:
        capture = _WorkerCapture(args)
        process = capture.process
        capture.start()
        worker_created = _process_created(process.pid)
        summary["worker_pid"] = process.pid
        wait_until = min(parent_end - _CLEANUP_RESERVE, config["deadline_monotonic"] + 10)
        phase = "observe-watchdog"
        receipt_path = directory / _RECEIPT
        while not receipt_path.is_file() and monotonic() < wait_until:
            require(not capture.overflow.is_set() and not capture.read_error.is_set(), "Probe Worker stream failed")
            if arm_record is None and (directory / "arm-result.json").is_file():
                arm_record = _load(directory / "arm-result.json")
                daemon = _capture_watchdog(arm_record)
            if process.poll() is not None and not (directory / "arm-intent.json").exists():
                raise RuntimeError("Probe Worker exited before watchdog dispatch")
            sleep(0.05)
        require(receipt_path.is_file(), "No watchdog receipt by the parent observation cut-off")
        exit_code = process.poll()
        observed = {
            "observed_monotonic": monotonic(), "observed_utc": time(), "receipt": _load(receipt_path),
            "worker_pid": process.pid, "worker_created": worker_created,
            "worker_alive": exit_code is None, "worker_exit_code": exit_code,
        }
        _write_new(directory / "parent-receipt-observation.json", observed)
        phase = "independent-absence"
        cli = DockerCLI(directory, timeout=5)
        runtime = _owned_runtime(directory, config, cli)
        container_id = _verify_receipt(directory, config, runtime, process, observed, summary)
        verify_absence(cli, container_id)
        summary["independent_full_id_absence"] = "VERIFIED"
        if case == "deadline":
            _write_new(directory / "parent-release.json", {"container_id": container_id, "worker_pid": process.pid})
            require(process.wait(timeout=max(0, min(3, parent_end - monotonic()))) == 0,
                    "Live Worker failed to exit after the parent release")
        summary["status"] = "WATCHDOG_PROBE_PASSED"
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        if capture is not None:
            try:
                if (case == "deadline" and process.poll() is None and (directory / _RECEIPT).is_file()
                        and not (directory / "parent-release.json").exists() and (directory / "container-id.json").is_file()):
                    identifier = _load(directory / "container-id.json")["id"]
                    _write_new(directory / "parent-release.json", {"container_id": identifier, "worker_pid": process.pid})
                    try:
                        process.wait(timeout=max(0, min(2, parent_end - monotonic())))
                    except subprocess.TimeoutExpired:
                        pass
                capture_record = capture.stop_and_record(directory / "worker-process.json", parent_end)
                require(not capture_record["output_exceeded"] and not capture_record["pipe_read_error"]
                        and capture_record["pipe_drain_confirmed"] and capture_record["exit_code"] is not None
                        and capture_record["stop_error"] is None,
                        "Probe Worker process evidence is incomplete")
            except Exception as error:
                summary["capture_error"] = {"type": type(error).__name__, "message": str(error)}
                summary["status"] = "FAILED"
        else:
            _write_new(directory / "worker-process.json", {"argv": args, "spawned": False, "exit_code": None})

        try:
            if arm_record is None and (directory / "arm-result.json").is_file():
                arm_record = _load(directory / "arm-result.json")
                daemon = _capture_watchdog(arm_record)
            summary["watchdog_process"] = _prove_daemon_exit(directory, arm_record, daemon)
            if summary["status"] != "WATCHDOG_PROBE_PASSED":
                if monotonic() > parent_end - _CLEANUP_RESERVE:
                    summary["fallback_cleanup"] = "UNCONFIRMED_INSUFFICIENT_PARENT_TIME"
                else:
                    summary["fallback_cleanup"] = _fallback(directory, config, process, arm_record, daemon, summary)
        except Exception as error:
            summary["fallback_error"] = {"type": type(error).__name__, "message": str(error)}
        finally:
            if daemon is not None:
                daemon.close()

        summary["descendant_status"] = (
            "SPAWNED" if (directory / "descendant.json").is_file() else
            "DISPATCHED_UNCONFIRMED" if (directory / "descendant-dispatch.json").is_file() else "NOT_DISPATCHED"
        )
        summary["elapsed_seconds"] = round(monotonic() - started, 3)
        if monotonic() > parent_end or summary["descendant_status"] != "SPAWNED":
            summary["status"] = "FAILED"
        _write_new(directory / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "WATCHDOG_PROBE_PASSED" else 1


def main():
    require(os.name == "nt" and sys.version_info[:2] == (3, 12)
            and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the fixed direct Windows watchdog Python 3.12 interpreter")
    args = sys.argv[1:]
    if len(args) == 3 and args[0] == "--worker" and args[1] in _CASES:
        return _worker(args[1], _path(args[2]))
    require(len(args) == 2 and args[0] in _CASES, "Expected one watchdog case and a new evidence directory name")
    return _run_parent(args[0], _path(args[1]))


if __name__ == "__main__":
    raise SystemExit(main())
