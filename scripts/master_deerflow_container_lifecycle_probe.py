"""Verify one abnormal Kernel/Worker lifecycle against the pinned Gateway release."""

import argparse
import ctypes
from dataclasses import asdict
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import site
import subprocess
import sys
from time import monotonic, sleep, time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.master_deerflow_container_broker_probe import MODEL, _BOOKS, _claim, _read_evidence, ledger_scope
from scripts.master_deerflow_container_kernel_probe import kernel_json
from scripts.master_deerflow_container_probe import ready, require, save_json, verify_absence
from scripts.master_deerflow_container_restore_probe import (
    Generation, _cleanup_generation, _create_and_arm, _kernel_close, _require_watchdog_receipt,
    _revoke_probe_authority, _wait_for, verified_release,
)
from scripts.master_deerflow_l2_release_probe import EVIDENCE, HOST_PYTHON, IMAGE_ID, SITE_PACKAGES, _image_profile
from scripts.master_deerflow_run import kernel_api


MODES = ("cancel", "deadline", "worker_lost", "gateway_crash")
_NAME = re.compile(r"[a-z][a-z0-9-]{0,79}")
_HASH = re.compile(r"[a-f0-9]{64}")
_FENCE = {"identity", "lease_id", "fencing_token"}
_LEASE_SECONDS = 10
_WORKER_EXIT = 23


def cleanup_proof(mode, identity, receipt, *, independently_absent, watchdog_exit_code, exit_receipt=None):
    container_id = identity["container_id"]
    _require_watchdog_receipt(receipt, attempt_id=identity["attempt_id"], instance_id=identity["instance_id"],
                              container_id=container_id, reason=mode)
    require(mode in MODES and independently_absent is True and type(watchdog_exit_code) is int
            and watchdog_exit_code == 0 and identity["image_id"] == IMAGE_ID
            and _HASH.fullmatch(identity["profile_sha256"]), "Cleanup lacks independent absence or exact watchdog exit")
    exit_code = None
    if mode == "gateway_crash":
        require(isinstance(exit_receipt, dict) and exit_receipt.get("id") == container_id
                and exit_receipt.get("status") == "exited" and exit_receipt.get("oom_killed") is False
                and type(exit_receipt.get("exit_code")) is int and exit_receipt["exit_code"] != 0,
                "Gateway crash requires the exact non-OOM container exit receipt")
        exit_code = exit_receipt["exit_code"]
    return {"instance_id": identity["instance_id"], "container_id": container_id, "reason": mode,
            "container_absent": True, "container_exit_code": exit_code, "observed_image_id": IMAGE_ID,
            "observed_profile_sha256": identity["profile_sha256"]}


def running_evidence(identity, run, request, state):
    from adapters.executors.deerflow.container_broker import make_request

    attempt_id, run_id = identity["attempt_id"], identity["run_id"]
    require(isinstance(run, dict) and (run.get("status"), run.get("thread_id"), run.get("run_id"))
            == ("running", attempt_id, run_id)
            and request == make_request(run_id, identity["input_sha256"])
            and state.get("attempt_id") == attempt_id and state.get("status") == "RUNNING"
            and state.get("deerflow_run_id") == run_id and state.get("deerflow_gateway_status") == "running"
            and not state.get("deerflow_terminal_event_seen"), "Native Run or mailbox does not match the active Kernel Run")
    return {"run": run, "request_id": request["request_id"], "input_sha256": identity["input_sha256"],
            "observed_utc": time()}


def cancel_evidence(identity, run, state, earlier_fence, *, previous_cursor):
    attempt_id, run_id = identity["attempt_id"], identity["run_id"]
    cancel = state.get("deerflow_cancellation") or {}
    require(isinstance(run, dict) and (run.get("status"), run.get("thread_id"), run.get("run_id"))
            == ("interrupted", attempt_id, run_id)
            and state.get("attempt_id") == attempt_id and state.get("status") == "CANCELLED"
            and state.get("deerflow_run_id") == run_id and state.get("deerflow_gateway_status") == "interrupted"
            and state.get("deerflow_terminal_event_seen") is True
            and state.get("deerflow_event_cursor", 0) > previous_cursor
            and state.get("fencing_token") and state["fencing_token"] != earlier_fence
            and cancel.get("run_id") == run_id and cancel.get("gateway_status") == "interrupted"
            and cancel.get("cancel_http") in (202, 204), "Native cancellation, fence rotation or terminal journal is missing")
    return {"run": run, "cancel_http": cancel["cancel_http"], "journal_cursor_before": previous_cursor,
            "journal_cursor_after": state["deerflow_event_cursor"], "kernel_fence_rotated": True}


def _conflict(kernel, path, body, detail):
    response = kernel.request("POST", path, json=body, follow_redirects=False)
    require(response.status_code == 409 and response.json().get("detail") == detail,
            f"Expected exact Kernel rejection ({detail})")
    return response.status_code


def submit_cleanup(kernel, path, fence, proof, *, cutoff_utc=None):
    body = {**fence, **proof}
    mode = proof["reason"]
    timing = {}
    if mode == "deadline":
        require(type(cutoff_utc) in (float, int) and math.isfinite(cutoff_utc) and time() < cutoff_utc,
                "Original deadline missed the early Kernel check")
        timing["pre_deadline_http"] = _conflict(kernel, path, body, "container deadline has not elapsed")
    if mode in ("deadline", "worker_lost"):
        require(type(cutoff_utc) in (float, int) and math.isfinite(cutoff_utc), "Missing original Kernel cutoff")
        wait = cutoff_utc - time()
        require(wait <= 36, "Kernel cutoff lies outside the bounded observation window")
        if wait > 0:
            sleep(wait + 0.05)
        timing["kernel_cutoff_utc"] = cutoff_utc
        timing["cleanup_submitted_utc"] = time()
        require(timing["cleanup_submitted_utc"] >= cutoff_utc, "Kernel cutoff has not naturally elapsed")
    response = kernel.request("POST", path, json=body, follow_redirects=False)
    require(response.status_code == 200, f"Kernel cleanup returned HTTP {response.status_code}")
    closure = response.json()
    replay = kernel.request("POST", path, json=body, follow_redirects=False)
    require(replay.status_code == 200 and replay.json() == closure, "Cleanup replay changed its receipt")
    timing.update(cleanup_http=response.status_code, replay_http=replay.status_code)
    changed = {**body, "container_exit_code": (body["container_exit_code"] or 0) + 1}
    timing["changed_proof_http"] = _conflict(kernel, path, changed, "conflicting container cleanup proof")
    return closure, timing


def verify_worker_identity(spec, identity, *, worker_pid, worker_created, deadline_utc):
    cutoff = spec.get("deadline_monotonic")
    require(spec.get("worker_pid") == worker_pid and spec.get("worker_created") == worker_created
            and type(worker_pid) is int and worker_pid > 0 and type(worker_created) is int and worker_created > 0
            and spec.get("container_id") == identity["container_id"] and _HASH.fullmatch(identity["container_id"])
            and all(spec["profile"].get(key) == identity[key] for key in ("attempt_id", "instance_id", "image_id"))
            and type(cutoff) in (float, int) and 0 < cutoff <= identity["deadline_monotonic"]
            and 0 <= deadline_utc - spec["deadline_utc"] < 1, "Watchdog is not bound to the exact Worker and cutoff")


def _utc(value):
    return datetime.fromisoformat(value).timestamp()


def _path(attempt_id):
    return f"/api/v1/attempts/{attempt_id}/deerflow-container"


def _attempt(kernel, identity):
    return kernel_json(kernel, "GET", f"/api/v1/attempts/{identity['attempt_id']}")


def _prepare(kernel, directory, release, owned, summary):
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI
    from packages.contracts.deerflow_context import digest, dispatch_prompt

    order, context, pinned, grant = _claim(kernel, release, owned)
    fence = order.model_dump(mode="json", include=_FENCE)
    attempt_id, instance_id = order.attempt_id, str(uuid4())
    input_hash = digest(dispatch_prompt(order.task_input, grant))
    prepared = kernel_json(kernel, "POST", f"/api/v2/host/attempts/{attempt_id}/deerflow-dispatch",
                           {**fence, "model_name": MODEL, "phase": "prepare"})
    require(prepared["decision"] == "ALLOW" and prepared["grant_id"] == grant and prepared["input_sha256"] == input_hash,
            "Prepared dispatch differs from the approved work order")
    cli = DockerCLI(directory, timeout=10)
    profile = _image_profile(cli, attempt_id, instance_id, monotonic() + 10)
    template = profile.template_sha256()
    require(template == release["profile_template_sha256"], "Container profile differs from the pinned release")
    profile_hash = ContainerRuntime._profile_digest(profile)
    registration = {"instance_id": instance_id, "image_id": IMAGE_ID, "profile_sha256": profile_hash,
                    "execution_manifest_sha256": pinned["sha256"], "context_manifest_sha256": context["sha256"],
                    "profile_template_sha256": template, "limit_ms": 120_000}
    registered = kernel_json(kernel, "POST", _path(attempt_id), {**fence, **registration})
    require(registered["state"] == "REGISTERED" and registered["grant_id"] == grant
            and all(registered[key] == value for key, value in registration.items()), "Kernel registration differs")
    deadline = _utc(registered["deadline_at"])
    runtime = ContainerRuntime(profile, directory, cli, deadline=monotonic() + deadline - time(), deadline_utc=deadline)
    owned["generation"] = Generation(runtime)
    summary.update(**registration, attempt_id=attempt_id, grant_id=grant, input_sha256=input_hash,
                   deadline_at=registered["deadline_at"], deadline_monotonic=runtime.deadline)


def _start_native(kernel, order, generation, identity, *, late_dispatch=False):
    from adapters.executors.deerflow import container_watchdog as watch
    from adapters.executors.deerflow.container_runtime import ContainerRuntime
    from adapters.executors.deerflow.container_threads import ContainerThreads
    from adapters.executors.deerflow.worker import DeerFlowWorker

    base, container_id = generation.runtime, generation.container_id
    identity["container_id"] = container_id
    path = _path(order.attempt_id) + "/observe"
    observe = {**order.model_dump(mode="json", include=_FENCE), **{
        key: identity[key] for key in ("instance_id", "container_id", "image_id", "profile_sha256")}}
    kernel_json(kernel, "POST", path, {**observe, "state": "created"})
    spec = watch._read_object(base.directory / "watchdog-spec.json", "Missing owned watchdog specification")
    automatic_cleanup = spec["deadline_monotonic"] - watch._CLEANUP_MARGIN
    runtime = ContainerRuntime(base.profile, base.directory, base.cli, deadline=automatic_cleanup,
                               deadline_utc=_utc(identity["deadline_at"]))
    require(runtime.start() == container_id, "Start changed the full container ID")
    runtime.install({"attempt_id": order.attempt_id, "instance_id": identity["instance_id"], "container_id": container_id,
                     "grant_id": identity["grant_id"], "prompt_sha256": identity["input_sha256"],
                     "files": {}, "mode": "text-broker"})
    health = ContainerRuntime(base.profile, base.directory, base.cli, deadline=min(runtime.deadline, monotonic() + 30))
    save_json(base.directory, "readiness.json", ready(health))
    state = kernel_json(kernel, "POST", path, {**observe, "state": "running"})
    require(state["state"] == "RUNNING" and state["container_id"] == container_id
            and state["deadline_at"] == identity["deadline_at"], "Wrong running container observation")
    if late_dispatch:
        sleep(max(0, automatic_cleanup - 15 - monotonic()))
        require(12 <= automatic_cleanup - monotonic() <= 16, "No bounded late-dispatch window before watchdog cleanup")
    start = monotonic()
    runtime.deadline = min(runtime.deadline, start + 30)
    worker = DeerFlowWorker(kernel, ContainerThreads(runtime), MODEL)
    run_id = worker.start(order)["run_id"]
    identity["run_id"] = run_id

    def mailbox():
        run = worker.poll(order, run_id)
        require(run["status"] in ("pending", "running"), "Native text Run ended before the bound mailbox appeared")
        return runtime.pull_provider_request(container_id) if run["status"] == "running" else None

    request = _wait_for(min(runtime.deadline, start + 26), mailbox, lambda value: value is not None,
                        "Native Run did not publish the bound text mailbox")
    run = worker.poll(order, run_id)
    state = _attempt(kernel, identity)
    identity["native_running"] = {**running_evidence(identity, run, request, state), "elapsed_since_dispatch_s": monotonic() - start}
    require(monotonic() < min(runtime.deadline, start + 28), "Native fault-injection window elapsed")
    return runtime, worker, state


def _gateway_crash(runtime, container_id):
    from scripts.master_deerflow_container_limits_probe import _exit_receipt

    runtime._require_intent()
    require(_HASH.fullmatch(container_id) and runtime._known_id() == container_id
            and runtime._ownership(container_id, container_id) == (container_id, True), "Refusing to signal an unowned Gateway")
    runtime._inspect(container_id)
    result = runtime.cli.run(("container", "kill", "--signal=KILL", container_id), deadline=runtime.deadline)
    require(result.error is None and result.returncode == 0 and result.stdout.strip() == container_id.encode("ascii"),
            "Exact Gateway crash injection failed")
    receipt = _wait_for(min(runtime.deadline, monotonic() + 8),
                        lambda: _exit_receipt(runtime, runtime.cli, container_id), lambda value: value is not None,
                        "No Gateway exit receipt before removal")
    require(receipt["exit_code"] != 0 and receipt["oom_killed"] is False, "Injected exit was not a non-OOM Gateway crash")
    return receipt


def _autonomous_cleanup(generation, mode, report):
    from adapters.executors.deerflow import container_watchdog as watch

    runtime = generation.runtime
    path = runtime.directory / "watchdog-receipt.json"
    cutoff = min(runtime.deadline, monotonic() + 40) if mode == "worker_lost" else runtime.deadline
    _wait_for(cutoff, path.is_file, bool, "No autonomous watchdog receipt by the original cutoff")
    require(not (runtime.directory / "watchdog-stop.json").exists(), "Autonomous cleanup received an explicit stop signal")
    spec = watch._read_object(runtime.directory / "watchdog-spec.json", "Missing owned watchdog specification")
    generation.receipt = watch._validate_receipt(watch._read_object(path, "Invalid autonomous watchdog receipt"),
                                                 runtime, generation.container_id, watch._spec_hash(spec))
    _cleanup_generation(generation, mode, report)


def _exercise_local(kernel, owned, summary):
    order, generation = owned["order"], owned["generation"]
    report = summary["cleanup"]
    mode = summary["mode"]
    summary["phase"] = "arm-and-start-native"
    _create_and_arm(generation, report)
    runtime, worker, state = _start_native(kernel, order, generation, summary, late_dispatch=mode == "deadline")
    summary["phase"] = mode
    if mode == "cancel":
        run_id = summary["run_id"]
        run = worker.cancel(order, run_id)
        current = _attempt(kernel, summary)
        if not current.get("deerflow_terminal_event_seen") or run["status"] != "interrupted":
            run = _wait_for(min(runtime.deadline, monotonic() + 10), lambda: worker.poll(order, run_id),
                            lambda value: value["status"] == "interrupted"
                            and _attempt(kernel, summary).get("deerflow_terminal_event_seen") is True,
                            "Native cancellation did not durably interrupt the Run")
            current = _attempt(kernel, summary)
        summary["native_cancel"] = cancel_evidence(summary, run, current, order.fencing_token,
                                                    previous_cursor=state.get("deerflow_event_cursor", 0))
    elif mode == "gateway_crash":
        summary["gateway_exit"] = _gateway_crash(runtime, generation.container_id)
        save_json(runtime.directory, "gateway-exit.json", summary["gateway_exit"])
    if mode == "deadline":
        from adapters.executors.deerflow import container_watchdog as watch

        spec = watch._read_object(runtime.directory / "watchdog-spec.json", "Missing deadline watchdog specification")
        with_worker = watch.ProcessHandle(os.getpid(), spec["worker_created"])
        try:
            verify_worker_identity(spec, summary, worker_pid=os.getpid(), worker_created=with_worker.created,
                                   deadline_utc=_utc(summary["deadline_at"]))
            _autonomous_cleanup(generation, mode, report)
            absence_observed_utc = time()
            require(with_worker.alive() and absence_observed_utc < _utc(summary["deadline_at"]),
                    "Live Worker and independent absence were not observed before the original deadline")
        finally:
            with_worker.close()
        summary.update(worker_alive_at_watchdog_receipt=True, absence_observed_utc=absence_observed_utc)
    else:
        _cleanup_generation(generation, mode, report)


def _finalize(kernel, owned, summary):
    from services.control_plane.host import fingerprint
    from services.control_plane.store import Store

    summary["phase"] = "kernel-cleanup-and-replay"
    order, generation = owned["order"], owned["generation"]
    mode, report = summary["mode"], summary["cleanup"]
    proof = cleanup_proof(mode, summary, generation.receipt, independently_absent=generation.absent,
                          watchdog_exit_code=report.get("watchdog_exit_code"), exit_receipt=summary.get("gateway_exit"))
    require(generation.acknowledged and not report.get("local_fallback"), "Expected an acknowledged independent watchdog")
    state = _attempt(kernel, summary)
    fence = order.model_dump(mode="json", include=_FENCE)
    container = state["deerflow_container"]
    require(state["attempt_id"] == order.attempt_id and state["deerflow_run_id"] == summary["run_id"]
            and state["status"] == ("CANCELLED" if mode == "cancel" else "RUNNING")
            and state["host_identity"] == fence["identity"] and state["lease_id"] == fence["lease_id"]
            and (state["fencing_token"] == fence["fencing_token"]) == (mode != "cancel")
            and container["state"] == "RUNNING" and all(container.get(key) == summary[key] for key in (
                "instance_id", "container_id", "image_id", "profile_sha256", "deadline_at", "grant_id")),
            "Persisted Kernel Attempt, Run, fence or container differs before cleanup")
    if mode != "cancel":
        require(state.get("deerflow_gateway_status") == "running" and not state.get("deerflow_terminal_event_seen"),
                "Forced closure crossed a persisted terminal observation")
    cutoff = None
    if mode == "deadline":
        cutoff = _utc(summary["deadline_at"])
    elif mode == "worker_lost":
        require(state["lease_expires_at"] == summary["worker_loss"]["lease_expires_at"], "Worker lease changed after loss")
        cutoff = _utc(state["lease_expires_at"])
    closure, timing = submit_cleanup(kernel, _path(order.attempt_id) + "/cleanup", fence, proof, cutoff_utc=cutoff)
    closed = _attempt(kernel, summary)
    db = Store()
    grant = summary["grant_id"]
    require(all(closure.get(key) == summary[key] for key in ("attempt_id", "instance_id", "container_id", "run_id"))
            and closure.get("reason") == mode and closure.get("proof_sha256") == fingerprint(proof)
            and closure.get("kernel_lease") == "CLOSED" and closure.get("native_lease") == "UNAVAILABLE"
            and closure.get("container_absent") is True and closure.get("process_cleanup_status") == "CLEANED"
            and closure.get("assurance") == "host_reported_container_observation"
            and closure.get("grant_status") == {grant: "REVOKED"}
            and closed["status"] == "CANCELLED" and closed["deerflow_run_id"] == summary["run_id"]
            and closed["fencing_token"] != fence["fencing_token"] and closed["lease_expires_at"] is None
            and closed["execution_lease_closed"] is True and closed["deerflow_container"]["state"] == "CLOSED"
            and closed["deerflow_container"]["lifecycle_receipt"] == closure
            and db.get("policy_grants", grant)["status"] == "REVOKED"
            and not db.list("host_results") and not db.list("provider_events"), "Wrong durable closure or unexpected result/Provider activity")
    if mode == "deadline":
        deadline = closed["dedicated_deadline"]
        require(deadline["deadline_at"] == summary["deadline_at"] and _utc(deadline["expired_at"]) >= cutoff,
                "Kernel did not durably expire the original deadline")
    save_json(generation.runtime.directory, "kernel-cleanup.json", {"proof": proof, "receipt": closure, **timing})
    summary.update(kernel_cleanup=closure, kernel_lease_expires_at=None, kernel_attempt_status="CANCELLED",
                   conflict_replay=timing, host_results=0, provider_events=0)


class _DetachedWatchdog:
    """Observe the actual exit code from the process handle held before Worker loss."""

    def __init__(self, pid, created):
        from adapters.executors.deerflow.container_watchdog import ProcessHandle

        self.owner = ProcessHandle(pid, created)
        self.pid = pid
        self.exit_code = self.owner.api.GetExitCodeProcess
        self.exit_code.argtypes = (ctypes.wintypes.HANDLE, ctypes.POINTER(ctypes.wintypes.DWORD))
        self.exit_code.restype = ctypes.wintypes.BOOL

    def poll(self):
        if self.owner.alive():
            return None
        result = ctypes.wintypes.DWORD()
        if not self.exit_code(self.owner.handle, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return result.value

    def wait(self, timeout):
        return _wait_for(monotonic() + timeout, self.poll, lambda value: value is not None,
                         "Detached watchdog did not exit")

    def close(self):
        self.owner.close()


def _record_worker(owned, summary):
    capture = owned.get("capture")
    if capture is None or "worker_process" in summary:
        return
    generation = owned["generation"]
    summary["worker_process"] = capture.stop_and_record(generation.runtime.directory / "worker-process.json", monotonic() + 5)
    record = summary["worker_process"]
    require(record["pipe_drain_confirmed"] and not record["output_exceeded"] and not record["pipe_read_error"]
            and record["stop_error"] is None and record["exit_code"] is not None, "Worker process evidence is incomplete")


def _exercise_worker_lost(owned, summary):
    from adapters.executors.deerflow import container_watchdog as watch
    from adapters.executors.deerflow.container_runtime import _read_object, _write_new
    from scripts.master_deerflow_container_watchdog_probe import _WorkerCapture, _process_created

    summary["phase"] = "worker-loss-arm"
    generation, report = owned["generation"], summary["cleanup"]
    runtime = generation.runtime
    directory = runtime.directory
    deadline_utc = _utc(summary["deadline_at"])
    spec = {key: summary[key] for key in ("attempt_id", "instance_id", "grant_id", "input_sha256", "image_id",
                                         "profile_sha256", "deadline_at")}
    _write_new(directory / "worker-config.json", {**spec, "deadline_monotonic": runtime.deadline, "parent_pid": os.getpid(),
               "parent_created": _process_created(os.getpid()), "profile": asdict(runtime.profile)})
    (directory / "worker-ledger").mkdir(mode=0o700)
    owned["capture_launch_unconfirmed"] = True
    try:
        capture = _WorkerCapture([str(HOST_PYTHON), "-B", str(Path(__file__).resolve()), "--worker", "worker_lost", directory.name])
    except OSError:
        owned["capture_launch_unconfirmed"] = False
        raise
    owned["capture"] = capture
    owned["capture_launch_unconfirmed"] = False
    capture.start()
    process = capture.process
    child_created = _process_created(process.pid)
    child = watch.ProcessHandle(process.pid, child_created)
    try:
        def live_arm():
            require(not capture.overflow.is_set() and not capture.read_error.is_set() and child.alive()
                    and process.poll() is None, "Worker exited or lost output before watchdog confirmation")
            return (directory / "arm-result.json").is_file()

        _wait_for(min(runtime.deadline - watch._CLEANUP_MARGIN, monotonic() + 30), live_arm, bool,
                  "Worker did not acknowledge its watchdog")
        arm = _read_object(directory / "arm-result.json", "Invalid Worker arm result")
        require(arm.get("acknowledged") is True and arm.get("spawned") is True and arm.get("exitcode") is None
                and type(arm.get("created")) is int and arm["created"] > 0 and type(arm.get("pid")) is int
                and arm["pid"] not in (os.getpid(), process.pid), "Worker arm has no exact live watchdog identity")
        watchdog_spec = _read_object(directory / "watchdog-spec.json", "Missing Worker watchdog specification")
        require(watch.validate_spec(watchdog_spec) == runtime.profile, "Worker watchdog has a different pinned profile")
        container_id = runtime._known_id()
        require(container_id is not None, "Worker watchdog has no original full container ID")
        generation.create_sent, generation.container_id = True, container_id
        summary["container_id"] = container_id
        verify_worker_identity(watchdog_spec, summary, worker_pid=process.pid, worker_created=child_created,
                               deadline_utc=deadline_utc)
        ack = _read_object(directory / "watchdog-ready.json", "Missing Worker watchdog acknowledgment")
        require(ack == {"watchdog_pid": arm["pid"], **watchdog_spec}, "Acknowledgment is from a different watchdog")
        generation.monitor = _DetachedWatchdog(arm["pid"], arm["created"])
        require(generation.monitor.poll() is None and child.alive(), "Worker or watchdog exited before the loss handshake")
        generation.acknowledged = True
        report.update(watchdog_acknowledged=True, watchdog_pid=arm["pid"], watchdog_created=arm["created"],
                      worker_pid=process.pid, worker_created=child_created)
        _write_new(directory / "worker-arm-confirmed.json", {"container_id": container_id, "watchdog_pid": arm["pid"]})

        summary["phase"] = "worker-loss-exit-and-watchdog"
        code = process.wait(timeout=min(60, max(1, watchdog_spec["deadline_monotonic"] - watch._CLEANUP_MARGIN - monotonic())))
        require(code == _WORKER_EXIT and not child.alive(), "Worker did not exit by the fixed loss injection")
        _record_worker(owned, summary)
        require(not summary["worker_process"]["parent_kill_attempted"], "Parent terminated the Worker before observed loss")
        loss = _read_object(directory / "worker-loss.json", "Missing native running and heartbeat evidence")
        require(all(loss.get(key) == summary[key] for key in ("attempt_id", "instance_id", "container_id"))
                and loss.get("worker_pid") == process.pid and loss.get("worker_created") == child_created
                and loss.get("run_id") == loss["native_running"]["run"]["run_id"]
                and loss["native_running"]["run"]["status"] == "running"
                and loss["native_running"]["observed_utc"] <= _utc(loss["heartbeat_at"]) < _utc(loss["lease_expires_at"])
                and 9 <= _utc(loss["lease_expires_at"]) - _utc(loss["heartbeat_at"]) <= _LEASE_SECONDS,
                "Worker loss evidence lacks the bound native Run or the short Kernel lease")
        summary.update(worker_loss=loss, run_id=loss["run_id"], native_running=loss["native_running"])
        _autonomous_cleanup(generation, "worker_lost", report)
        require(generation.receipt["cleanup_started_utc"] >= _utc(loss["heartbeat_at"]),
                "Watchdog cleanup began before the Worker renewed its short lease")
    finally:
        child.close()


def _worker(directory):
    from adapters.executors.deerflow import container_watchdog as watch
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI, _read_object, _write_new
    from packages.contracts.v2 import WorkOrder
    from scripts.master_deerflow_container_watchdog_probe import _process_created, _record_arm
    from services.control_plane.store import Store

    identity = _read_object(directory / "worker-config.json", "Missing parent-owned Worker configuration")
    require(identity["parent_pid"] == os.getppid(), "Worker was not launched by the owning parent")
    parent = watch.ProcessHandle(identity["parent_pid"], identity["parent_created"])
    try:
        require(parent.alive(), "Lifecycle probe parent is no longer alive")
        profile = ContainerProfile(**{**identity["profile"], "image_env": tuple(identity["profile"]["image_env"])})
        require((profile.attempt_id, profile.instance_id, profile.image_id)
                == (identity["attempt_id"], identity["instance_id"], IMAGE_ID)
                and ContainerRuntime._profile_digest(profile) == identity["profile_sha256"], "Worker profile is foreign")
        deadline = _utc(identity["deadline_at"])
        original_cutoff = identity["deadline_monotonic"]
        require(type(original_cutoff) in (int, float) and math.isfinite(original_cutoff) and original_cutoff > 0,
                "Missing original monotonic Worker cutoff")
        runtime = ContainerRuntime(profile, directory, DockerCLI.reopen(directory, timeout=10),
                                   deadline=min(original_cutoff, monotonic() + deadline - time()), deadline_utc=deadline)
        generation = Generation(runtime)
        home = directory / "worker-home"
        home.mkdir(mode=0o700)
        os.environ.update(HOME=str(home), USERPROFILE=str(home))
        with ledger_scope(directory / "worker-ledger"), kernel_api(directory) as kernel:
            record = Store().get("host_work_orders", identity["attempt_id"])
            order = WorkOrder.model_validate(record["order"])
            registered = _attempt(kernel, identity)["deerflow_container"]
            require(record["claim_key"] == "text-broker-probe-claim" and order.attempt_id == identity["attempt_id"]
                    and registered["state"] == "REGISTERED" and all(registered.get(key) == identity[key] for key in (
                        "attempt_id", "instance_id", "image_id", "profile_sha256", "deadline_at", "grant_id")),
                    "Worker configuration differs from the isolated Kernel registration")
            try:
                _create_and_arm(generation, {})
            finally:
                _record_arm(directory, generation.monitor, generation.receipt, generation.acknowledged)
            confirmation = directory / "worker-arm-confirmed.json"
            _wait_for(monotonic() + 15, confirmation.is_file, bool, "Parent did not hold the watchdog process handle")
            require(parent.alive() and _read_object(confirmation, "Invalid parent confirmation") == {
                "container_id": generation.container_id, "watchdog_pid": generation.monitor.pid}, "Wrong watchdog confirmation")
            active, _, _ = _start_native(kernel, order, generation, identity)
            fence = order.model_dump(mode="json", include=_FENCE)
            path = f"/api/v2/host/attempts/{order.attempt_id}/heartbeat"
            source = "scripts/master_deerflow_container_lifecycle_probe.py"
            renewed = WorkOrder.model_validate(kernel_json(kernel, "POST", path, {
                **fence, "lease_seconds": _LEASE_SECONDS, "source_ref": source}))
            attempt = _attempt(kernel, identity)
            expiry = attempt["lease_expires_at"]
            require(renewed.model_dump(mode="json", include=_FENCE) == fence
                    and renewed.lease_expires_at == datetime.fromisoformat(expiry) and attempt["heartbeat_source"] == source
                    and attempt["status"] == "RUNNING" and attempt["deerflow_run_id"] == identity["run_id"]
                    and 9 <= _utc(expiry) - time() <= _LEASE_SECONDS, "Short Worker lease did not bind to the original Run")
            _write_new(directory / "worker-loss.json", {key: identity[key] for key in (
                "attempt_id", "instance_id", "container_id", "run_id", "native_running")} | {
                "lease_expires_at": expiry, "heartbeat_at": attempt["heartbeat_at"], "worker_pid": os.getpid(),
                "worker_created": _process_created(os.getpid())})
            require(monotonic() < active.deadline, "Worker loss injection missed the native mailbox window")
            os._exit(_WORKER_EXIT)
    finally:
        parent.close()


def _recover_worker_generation(owned, generation, summary):
    from adapters.executors.deerflow import container_watchdog as watch
    from adapters.executors.deerflow.container_runtime import _read_object

    require(not owned.get("capture_launch_unconfirmed"), "Failure cleanup cannot race an unconfirmed Worker launch")
    capture = owned.get("capture")
    if capture is not None:
        try:
            _record_worker(owned, summary)
        except Exception as error:
            summary["worker_capture_error"] = {"type": type(error).__name__, "message": str(error)[:500]}
        require(capture.process.poll() is not None, "Failure cleanup cannot race a live Worker")
    runtime = generation.runtime
    generation.create_sent = generation.create_sent or os.path.lexists(runtime._intent)
    if capture is None or not generation.create_sent or generation.monitor is not None or not (runtime.directory / "watchdog-spec.json").is_file():
        return
    spec = _read_object(runtime.directory / "watchdog-spec.json", "Invalid unconfirmed watchdog specification")
    container_id = runtime._known_id()
    require(container_id is not None and spec.get("container_id") == container_id
            and watch.validate_spec(spec) == runtime.profile, "Unconfirmed watchdog belongs to a different container")
    path = runtime.directory / "watchdog-receipt.json"
    if path.is_file():
        generation.receipt = watch._validate_receipt(_read_object(path, "Invalid fallback watchdog receipt"),
                                                     runtime, container_id, watch._spec_hash(spec))
    elif (runtime.directory / "watchdog-ready.json").is_file():
        try:
            generation.receipt = watch.request_cleanup(runtime, container_id, "cancel", timeout=40)
        except (ValueError, OSError, RuntimeError) as error:
            summary["worker_watchdog_request_error"] = {"type": type(error).__name__, "message": str(error)[:500]}


def failure_cleanup(kernel, owned, generation, summary):
    from adapters.executors.deerflow.container_runtime import _quota_lock

    order = owned.get("order")
    revocation = None
    if order is not None:
        try:
            revocation = _revoke_probe_authority(kernel, order, claim_key="text-broker-probe-claim")
            summary["failure_authority_revocation"] = revocation
        except Exception as error:
            summary["authority_revocation_error"] = {"type": type(error).__name__, "message": str(error)[:500]}
    if generation is None:
        return
    report = summary["cleanup"]
    try:
        _recover_worker_generation(owned, generation, summary)
        if owned.get("capture") is not None and generation.monitor is None:
            # A partially armed child can still have launched a watchdog. Serialize fallback with it.
            with _quota_lock(generation.runtime.directory / "watchdog.lock"):
                _cleanup_generation(generation, "cancel", report)
        else:
            _cleanup_generation(generation, "cancel", report)
        if revocation is not None and not generation.create_sent:
            require(generation.container_id is None and generation.monitor is None,
                    "Uncreated closure requires a definitely unsubmitted creation")
            fence = order.model_dump(mode="json", include=_FENCE)
            summary["failure_kernel_cleanup"] = _kernel_close(kernel, order, fence, (generation,))
        elif revocation is not None and generation.absent:
            runtime = generation.runtime
            container_id = generation.container_id
            require(_HASH.fullmatch(container_id), "Failure closure requires independent full-ID absence")
            attempt = _attempt(kernel, {"attempt_id": order.attempt_id})
            fence = order.model_dump(mode="json", include=_FENCE)
            container = attempt["deerflow_container"]
            profile_hash = runtime._profile_digest(runtime.profile)
            require(attempt["status"] == "CANCELLED" and container["instance_id"] == runtime.profile.instance_id
                    and container["image_id"] == IMAGE_ID and container["profile_sha256"] == profile_hash
                    and container.get("container_id") in (None, container_id), "Failure closure is outside the cancelled generation")
            if container["state"] != "CLOSED":
                summary["failure_kernel_cleanup"] = kernel_json(kernel, "POST", _path(order.attempt_id) + "/cleanup", {
                    **fence, "instance_id": runtime.profile.instance_id, "container_id": container_id, "reason": "cancel",
                    "container_absent": True, "observed_image_id": IMAGE_ID, "observed_profile_sha256": profile_hash})
    except Exception as error:
        report["failure_cleanup_error"] = {"type": type(error).__name__, "message": str(error)[:500]}


def _require_empty_ledgers(directory):
    for name in _BOOKS:
        ledger, _ = _read_evidence(directory / "synthetic-provider" / "data" / name)
        require(all(ledger[key] == 0 for key in ("request_count", "total_tokens", "reserved_tokens", "cash_cost_cny"))
                and ledger["records"] == [], "Synthetic Provider ledger contains activity")


def _bootstrap():
    require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the verified direct Python 3.12.14 base interpreter")
    require(SITE_PACKAGES.is_dir(), "Project site-packages are unavailable")
    site.addsitedir(str(SITE_PACKAGES))
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_AUTH_REQUIRED="0", CEO_AGENT_SCHEDULER_INTERVAL="300",
                      PYTHON_DOTENV_DISABLED="1")


def _directory(mode, name):
    require(mode in MODES and isinstance(name, str) and _NAME.fullmatch(name)
            and EVIDENCE.is_dir() and EVIDENCE.resolve() == EVIDENCE,
            "Expected one known lifecycle mode and evidence directory name in the project")
    return EVIDENCE / name


def run_probe(mode, name):
    from packages.contracts.deerflow_inference import inference_policy_sha256

    directory = _directory(mode, name)
    release, release_sha = verified_release()
    require(release["egress_policy_sha256"] == inference_policy_sha256(), "Host inference policy differs from the release")
    directory.mkdir(mode=0o700, exist_ok=False)
    owned = {}
    summary = {"status": "FAILED", "mode": mode, "image_id": IMAGE_ID, "release_metadata_sha256": release_sha,
               "phase": "synthetic-ledger-enter", "cleanup": {}, "external_provider_requests": 0,
               "review_note": "未经人工抽验"}
    try:
        with ledger_scope(directory):
            summary["phase"] = "claim-and-register"
            try:
                with kernel_api(directory) as kernel:
                    _prepare(kernel, directory, release, owned, summary)
                    if mode != "worker_lost":
                        _exercise_local(kernel, owned, summary)
                        _finalize(kernel, owned, summary)
                if mode == "worker_lost":
                    _exercise_worker_lost(owned, summary)
                    with kernel_api(directory) as kernel:
                        _finalize(kernel, owned, summary)
                    _require_empty_ledgers(directory / "worker-ledger")
                _require_empty_ledgers(directory)
            except Exception as error:
                summary["error"] = {"phase": summary["phase"], "type": type(error).__name__, "message": str(error)[:500]}
                generation = owned.get("generation")
                try:
                    with kernel_api(directory) as kernel:
                        failure_cleanup(kernel, owned, generation, summary)
                except Exception as reopen_error:
                    summary["failure_kernel_reopen_error"] = {"type": type(reopen_error).__name__}
                    failure_cleanup(None, owned, generation, summary)
            summary["phase"] = "synthetic-ledger-exit"
        if "error" not in summary:
            summary.update(status="PASSED", phase="complete", synthetic_usage="EMPTY")
        else:
            summary["phase"] = summary["error"]["phase"]
    except Exception as error:
        summary["status"] = "FAILED"
        field = "ledger_scope_error" if "error" in summary else "error"
        summary[field] = {"phase": summary["phase"], "type": type(error).__name__, "message": str(error)[:500]}
    finally:
        generation = owned.get("generation")
        if generation is not None and isinstance(generation.monitor, _DetachedWatchdog):
            generation.monitor.close()
        save_json(directory, "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "PASSED" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("name", help="new evidence directory name")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        _bootstrap()
        if args.worker:
            directory = _directory(args.mode, args.name)
            require(args.mode == "worker_lost" and directory.is_dir() and directory.resolve() == directory,
                    "Internal Worker requires its existing owned evidence directory")
            _worker(directory)
            raise ValueError("Fixed Worker returned without the loss injection")
        return run_probe(args.mode, args.name)
    except Exception as error:
        print(f"Lifecycle probe failed ({type(error).__name__}): {str(error)[:500]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
