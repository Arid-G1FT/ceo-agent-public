"""Verify one offline checkpoint replacement in the pinned release image."""

from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import re
import site
import sys
from time import monotonic, sleep
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.master_deerflow_container_kernel_probe import (
    RemovedGateway, kernel_json, verify_artifacts, verify_review_protocol,
)
from scripts.master_deerflow_container_probe import FILES, ready, require, save_json, sha256, verify_absence
from scripts.master_deerflow_l2_release_probe import (
    CONTEXT as BUILD_CONTEXT, HOST_PYTHON, IMAGE_ID, SITE_PACKAGES, _document, _image_profile, _regular_file,
    verify_build_context,
)
from scripts.master_deerflow_run import kernel_api


EVIDENCE = ROOT / "evidence/v2/kernel"
RELEASE_EVIDENCE = EVIDENCE / "deerflow-l2-release-probe-20261124-a7/release-metadata.json"
MODEL = "offline-checkpoint-sales"
MODE = "checkpoint-sales-fixture"
PROMPT = "REGION=South; UNITS=17. SCOPE_832a1c782ba40edc. Create and present the regional brief and CSV."
EXPECTED_FILES = {"brief.md": b"# South sales\n\nSouth delivered 17 units.\n", "sales.csv": b"region,units\r\nSouth,17\r\n"}
_FULL_ID = re.compile(r"[a-f0-9]{64}")


def _require_watchdog_receipt(receipt, *, attempt_id, instance_id, container_id, reason):
    require(isinstance(container_id, str) and _FULL_ID.fullmatch(container_id) is not None
            and isinstance(receipt, dict) and receipt.get("attempt_id") == attempt_id
            and receipt.get("instance_id") == instance_id and receipt.get("container_id") == container_id
            and receipt.get("reason") == reason and receipt.get("status") == "VERIFIED"
            and receipt.get("container_absent") is True and receipt.get("absent_by_deadline") is True
            and receipt.get("process_cleanup_status") == "CLEANED" and receipt.get("monitor_error_type") is None,
            "Expected an exact, timely watchdog cleanup receipt")


def require_retirement(receipt, *, attempt_id, instance_id, container_id):
    _require_watchdog_receipt(receipt, attempt_id=attempt_id, instance_id=instance_id,
                              container_id=container_id, reason="checkpoint_replaced")


def sealed_manifest(receipt, identity):
    from adapters.executors.deerflow.container_checkpoint_io import _manifest_identity

    _manifest_identity(receipt)
    require(receipt["identity"] == identity, "Sealed checkpoint differs from the durable pause")
    return receipt


def replacement_payload(source, target_id, manifest, *, source_absent, native_proof, bootstrap_sha256):
    from adapters.executors.deerflow.container_checkpoint_io import _manifest_identity

    _manifest_identity(manifest)
    require(source_absent is True, "Independent source absence required before replacement")
    require(isinstance(target_id, str) and _FULL_ID.fullmatch(target_id) is not None
            and target_id != source["container_id"], "Replacement requires a different full container ID")
    require(isinstance(bootstrap_sha256, str) and _FULL_ID.fullmatch(bootstrap_sha256) is not None
            and isinstance(native_proof, dict) and native_proof.get("native_validated") is True
            and type(native_proof.get("snapshot_bytes")) is int
            and native_proof == {"bootstrap_sha256": bootstrap_sha256, "identity": manifest["identity"],
                                 "snapshot_sha256": manifest["sha256"], "snapshot_bytes": manifest["bytes"],
                                 "native_validated": True}, "Native restore proof differs from the target bootstrap or snapshot")
    return {**source, "target_container_id": target_id, "snapshot_sha256": manifest["sha256"],
            "source_absent": True, "restore_verified": True}


def verified_release():
    from packages.contracts.v2 import DeerFlowExecutionManifest

    with _regular_file(RELEASE_EVIDENCE, 256 * 1024) as (source, size):
        raw = source.read(size + 1)
    require(len(raw) == size, "Fixed release metadata changed during read")
    evidence = _document(raw)
    require(evidence.get("status") == "VERIFIED", "Fixed release is unverified")
    manifest = DeerFlowExecutionManifest.model_validate(evidence.get("execution_manifest")).model_dump(mode="json")
    require(manifest["image_id"] == IMAGE_ID
            and manifest["build_manifest_sha256"] == verify_build_context(BUILD_CONTEXT),
            "Release metadata differs from the pinned image or audited build context")
    return manifest, sha256(raw)


def _grant(kernel, order, action, params):
    request = {"capability": "deerflow", "actions": [action], "resource_path": f"deerflow/{order.task_id}",
               "environment": "local", "params": params}
    decision = kernel_json(kernel, "POST", "/api/v1/decisions", {
        "project_id": order.project_id, "requested_action": request, "reason": "Approve the fixed offline restore fixture.",
    })["decision_id"]
    kernel_json(kernel, "POST", f"/api/v1/decisions/{decision}/approve", {"approved_action": request})
    grant = kernel_json(kernel, "POST", "/api/v1/permissions/grants", {"node_id": order.node_id, "decision_id": decision})
    return grant["grant_id"]


def _claim(kernel, release, owned=None):
    from packages.contracts.deerflow_context import digest, freeze_execution_manifest
    from packages.contracts.v2 import WorkOrder

    identity = {"harness": "workflow_worker", "agent_id": "offline-restore-probe", "provider_session_id": str(uuid4())}
    capability = kernel_json(kernel, "POST", "/api/v2/host/capabilities", {
        "identity": identity, "model": MODEL,
        "tools": ["write_approved_file", "present_files", "read_scope_marker", "deerflow.dedicated_linux_container"],
        "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED",
        "events": "PARTIAL", "workspace": "isolated synthetic checkpoint fixture",
        "permission_coverage": "PARTIAL", "permission_gaps": ["Synthetic offline acceptance run."],
        "source_refs": ["scripts/master_deerflow_container_restore_probe.py"], "execution_manifest": release,
    })
    project = kernel_json(kernel, "POST", "/api/v1/projects", {
        "title": "Synthetic checkpoint restoration", "goal": "Restore one informational pause and two offline regional outputs.",
    })
    limits = {name: policy["max_bytes"] for name, policy in FILES.items()}
    task, = kernel_json(kernel, "POST", f"/api/v1/projects/{project['project_id']}/plan", {"tasks": [{
        "title": "Continue the synthetic regional files", "description": PROMPT, "permissions": ["deerflow"],
        "deerflow_context": "work-order/v1", "deerflow_output_files": list(FILES), "deerflow_output_limits": limits,
    }]})["tasks"]
    order = WorkOrder.model_validate(kernel_json(kernel, "POST", f"/api/v2/host/tasks/{task['task_id']}/claim", {
        "identity": identity, "capability_id": capability["capability_id"], "idempotency_key": "checkpoint-restore-claim",
    }))
    if owned is not None:
        owned["order"] = order
    context = order.task_input["deerflow_context"]
    pinned = order.task_input["deerflow_execution_manifest"]
    require(pinned == freeze_execution_manifest(release)
            and context["snapshot"]["execution_manifest_sha256"] == pinned["sha256"]
            and context["snapshot"]["output_policy"] == FILES, "Kernel did not freeze the release and output policy")
    grant_id = _grant(kernel, order, "run", {"model_name": MODEL, "prompt_sha256": digest(PROMPT),
        "deerflow_output_files": list(FILES), "deerflow_output_limits": limits,
        "deerflow_context_version": "work-order/v1", "deerflow_context_sha256": context["sha256"],
        "deerflow_execution_manifest_sha256": pinned["sha256"]})
    return order, context, pinned, grant_id


def _revoke_probe_authority(kernel, order, *, claim_key="checkpoint-restore-claim"):
    from services.control_plane.foundation import descendant_ids
    from services.control_plane.store import Store

    db = Store()
    attempt = db.get("attempts", order.attempt_id)
    task = db.get("tasks", order.task_id)
    node = db.get("responsibility_nodes", order.node_id)
    record = db.get("host_work_orders", order.attempt_id)
    original = record["order"]
    mutable = {"grant_refs", "lease_expires_at"}
    require([row["project_id"] for row in db.list("projects")] == [order.project_id]
            and [row["attempt_id"] for row in db.list("attempts")] == [order.attempt_id]
            and [row["task_id"] for row in db.list("tasks")] == [order.task_id]
            and task["project_id"] == node["project_id"] == order.project_id
            and task["node_id"] == order.node_id and attempt["task_id"] == order.task_id
            and attempt["host_identity"] == order.identity.model_dump()
            and record["claim_key"] == claim_key
            and record["attempt_id"] == order.attempt_id and record["task_id"] == order.task_id
            and {key: value for key, value in original.items() if key not in mutable}
                == order.model_dump(mode="json", exclude=mutable)
            and descendant_ids(db, order.node_id) == {order.node_id},
            "Authority revocation is restricted to the probe's isolated owner")
    revoked = kernel_json(kernel, "POST", f"/api/v1/responsibilities/{order.node_id}/revoke", {})
    grants = {row["grant_id"]: row["status"] for row in db.list("policy_grants", "node_id", order.node_id)}
    require(revoked["node_ids"] == [order.node_id] and all(status == "REVOKED" for status in grants.values()),
            "Probe authority was not fully revoked")
    current = db.get("attempts", order.attempt_id)
    return {"node_id": order.node_id, "grant_status": grants, "attempt_status": current["status"],
            "lease_expires_at": current.get("lease_expires_at")}


@dataclass
class Generation:
    runtime: object
    create_sent: bool = False
    container_id: str | None = None
    monitor: object = None
    acknowledged: bool = False
    receipt: dict | None = None
    cleanup_reason: str | None = None
    absent: bool = False


def _create_and_arm(generation, report):
    from adapters.executors.deerflow import container_watchdog as watch

    generation.create_sent = True
    generation.container_id = generation.runtime.create()
    report.update(container_id=generation.container_id, watchdog_acknowledged=False)
    try:
        generation.monitor = watch.arm(generation.runtime, generation.container_id)
    except watch.WatchdogArmError as error:
        generation.monitor, generation.receipt = error.process, error.receipt
        report["watchdog_receipt"] = error.receipt
        raise
    generation.acknowledged = True
    report.update(watchdog_acknowledged=True, watchdog_pid=generation.monitor.pid)


def _cleanup_generation(generation, reason, report):
    from adapters.executors.deerflow import container_watchdog as watch

    if not generation.create_sent or generation.absent:
        return
    runtime = generation.runtime
    container_id = generation.container_id or runtime._known_id()
    if container_id is None and runtime._intent.is_file():
        owned = runtime._ownership(runtime.profile.name, None, cleanup=True)
        if owned is not None:
            container_id = owned[0]
            runtime._remember(container_id)
    if container_id is None:
        verify_absence(runtime.cli, runtime.profile.name)
        report["independent_absence"] = "NAME_ONLY_UNRESOLVED_CREATE"
        return
    require(_FULL_ID.fullmatch(container_id) is not None, "Cleanup requires the exact full container ID")
    generation.container_id = container_id
    report["container_id"] = container_id
    if generation.monitor is not None and generation.receipt is None:
        generation.cleanup_reason = generation.cleanup_reason or reason
        try:
            generation.receipt = watch.request_cleanup(runtime, container_id, generation.cleanup_reason, timeout=40)
        except Exception as error:
            report["watchdog_cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
    report["watchdog_receipt"] = generation.receipt

    observed_absence = (generation.receipt or {}).get("container_absent") is True
    monitor_alive = generation.monitor is not None and generation.monitor.poll() is None
    if not observed_absence and not monitor_alive:
        # A failed or unarmed generation may only fall back once no monitor can write cleanup.
        runtime.cleanup()
        report["local_fallback"] = True
    verify_absence(runtime.cli, container_id)
    generation.absent = True
    report["independent_absence"] = "FULL_ID_VERIFIED"
    if generation.monitor is not None:
        report["watchdog_exit_code"] = generation.monitor.wait(timeout=5)


def _wait_for(deadline, read, accepts, message):
    while monotonic() < deadline:
        value = read()
        if accepts(value):
            return value
        sleep(min(0.25, max(0, deadline - monotonic())))
    raise TimeoutError(message)


def _pause(kernel, worker, order, parent, deadline):
    def check(run):
        require(run["status"] in ("pending", "running", "waiting_for_input"), "Parent did not pause for informational input")
        if run["status"] != "waiting_for_input":
            return False
        state = kernel_json(kernel, "GET", f"/api/v1/attempts/{order.attempt_id}")
        return (state.get("deerflow_run_id") == parent and state.get("deerflow_gateway_status") == "waiting_for_input"
                and state.get("deerflow_terminal_event_seen") is True and state.get("deerflow_event_cursor", 0) > 0)

    _wait_for(deadline, lambda: worker.poll(order, parent), check, "Parent pause journal did not become durable")
    state = kernel_json(kernel, "GET", f"/api/v1/attempts/{order.attempt_id}")
    checkpoint_id, interrupt_id = worker.gateway.pending_input(order.attempt_id)
    return {"attempt_id": order.attempt_id, "parent_run_id": parent, "checkpoint_id": checkpoint_id,
            "interrupt_id": interrupt_id, "journal_high_water": state["deerflow_event_cursor"]}


def _bootstrap(profile, container_id, grant_id, input_sha256):
    return {"attempt_id": profile.attempt_id, "instance_id": profile.instance_id, "container_id": container_id,
            "grant_id": grant_id, "prompt_sha256": input_sha256, "files": FILES, "mode": MODE}


def _kernel_close(kernel, order, fence, generations):
    require(all(not item.create_sent or item.absent for item in generations if item is not None),
            "Every created generation requires independent absence before Kernel closure")
    attempt = kernel_json(kernel, "GET", f"/api/v1/attempts/{order.attempt_id}")
    container = attempt.get("deerflow_container")
    if container is None:
        return None
    generation = next((item for item in generations if item and item.runtime.profile.instance_id == container["instance_id"]), None)
    require(generation is not None and attempt["host_identity"] == fence["identity"] and attempt["lease_id"] == fence["lease_id"],
            "Kernel cleanup current owner is outside the probe's created generations")
    runtime = generation.runtime
    profile_sha = runtime._profile_digest(runtime.profile)
    require(container["image_id"] == IMAGE_ID and container["profile_sha256"] == profile_sha
            and (container.get("container_id") is None or container["container_id"] == generation.container_id),
            "Kernel cleanup current generation differs from the owned identity")
    if container["state"] == "CLOSED":
        return container["lifecycle_receipt"]
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-container"
    owner = {**fence, "instance_id": runtime.profile.instance_id}
    if not generation.create_sent:
        verify_absence(runtime.cli, runtime.profile.name)
        return kernel_json(kernel, "POST", prefix + "/abandon", {**owner, "creation_outcome": "NOT_SENT", "name_absent": True})
    require(generation.absent and generation.container_id, "Kernel cleanup requires independent full-ID absence")
    reason = "success" if attempt["status"] == "SUBMITTED" else "cancel"
    if reason == "cancel" and attempt["status"] != "CANCELLED":
        kernel_json(kernel, "POST", f"/api/v2/host/attempts/{order.attempt_id}/cancel", {})
    return kernel_json(kernel, "POST", prefix + "/cleanup", {
        **owner, "container_id": generation.container_id, "reason": reason, "container_absent": True,
        "observed_image_id": IMAGE_ID, "observed_profile_sha256": profile_sha,
    })


def _verify_lineage(order, identity, child, resume_grant):
    from services.control_plane.store import Store

    db = Store()
    attempt = db.get("attempts", order.attempt_id)
    step, = attempt["deerflow_continuations"]
    require(attempt["deerflow_run_id"] == identity["parent_run_id"] and attempt["deerflow_current_run_id"] == child
            and attempt["deerflow_gateway_status"] == "success" and attempt["deerflow_terminal_event_seen"] is True
            and not attempt.get("deerflow_resume_pending")
            and all(step[key] == identity[key] for key in ("parent_run_id", "checkpoint_id", "interrupt_id"))
            and step["parent_event_cursor"] == identity["journal_high_water"] and step["parent_terminal_event_seen"] is True
            and step["parent_gateway_status"] == "waiting_for_input" and step["run_id"] == child
            and step["grant_id"] == resume_grant, "Kernel continuation lineage differs from the restored pause")
    rows = [row["payload"] for row in db.events(order.project_id, limit=1000)["items"] if row["event_type"] == "DEERFLOW_RUN_EVENT"]
    require(all(row["attempt_id"] == order.attempt_id for row in rows)
            and {row["run_id"] for row in rows} == {identity["parent_run_id"], child}
            and len({(row["run_id"], row["seq"]) for row in rows}) == len(rows), "Run journal ownership or uniqueness differs")
    parent_rows = [row for row in rows if row["run_id"] == identity["parent_run_id"]]
    child_rows = [row for row in rows if row["run_id"] == child]
    require(max(row["seq"] for row in parent_rows) == identity["journal_high_water"]
            and min(row["seq"] for row in child_rows) > identity["journal_high_water"]
            and max(row["seq"] for row in child_rows) == attempt["deerflow_event_cursor"]
            and all(sum(row["event_type"] == "run.terminal" for row in run_rows) == 1 for run_rows in (parent_rows, child_rows)),
            "Restored Run journal does not continue its durable watermark")
    return {"continuation": step, "parent_journal_rows": len(parent_rows), "child_journal_rows": len(child_rows),
            "child_journal_high_water": attempt["deerflow_event_cursor"]}


def exercise(kernel, directory, deadline, summary):
    from adapters.executors.deerflow.container_checkpoint_transport import CheckpointTransport
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI
    from adapters.executors.deerflow.container_threads import ContainerThreads
    from adapters.executors.deerflow.worker import DeerFlowWorker
    from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
    from services.control_plane.store import Store

    class ObservedThreads(ContainerThreads):
        continuation_posts = 0

        def _request(self, method, path, body=None, **kwargs):
            if method == "POST" and isinstance(body, dict) and "resume" in body.get("command", {}):
                self.continuation_posts += 1
            return super()._request(method, path, body, **kwargs)

    source = target = order = fence = closure = None
    owned = {}
    reports = summary["cleanups"]
    phase = "release-evidence"
    try:
        release, release_sha = verified_release()
        summary.update(release_metadata_sha256=release_sha, build_manifest_sha256=release["build_manifest_sha256"])
        phase = "claim-and-prepare"
        order, context, pinned, grant = _claim(kernel, release, owned)
        attempt_id = order.attempt_id
        fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        prefix = f"/api/v1/attempts/{attempt_id}/deerflow-container"
        summary.update(attempt_id=attempt_id, task_id=order.task_id, run_grant_id=grant)
        prepared = kernel_json(kernel, "POST", f"/api/v2/host/attempts/{attempt_id}/deerflow-dispatch",
                               {**fence, "model_name": MODEL, "phase": "prepare"})
        input_sha = digest(dispatch_prompt(order.task_input, grant))
        require(prepared["decision"] == "ALLOW" and prepared["grant_id"] == grant and prepared["input_sha256"] == input_sha,
                "Kernel dispatch differs from the authorized checkpoint input")
        cli = DockerCLI(directory, timeout=10)
        phase = "source-register"
        profile = _image_profile(cli, attempt_id, str(uuid4()), deadline)
        template = profile.template_sha256()
        require(template == release["profile_template_sha256"], "Image profile template differs from the release")
        profile_sha = ContainerRuntime._profile_digest(profile)
        source = Generation(ContainerRuntime(profile, directory, cli, deadline=deadline))
        registration = {"instance_id": profile.instance_id, "image_id": IMAGE_ID, "profile_sha256": profile_sha,
                        "profile_template_sha256": template, "execution_manifest_sha256": pinned["sha256"],
                        "context_manifest_sha256": context["sha256"], "limit_ms": int((deadline - monotonic()) * 1000)}
        registered = kernel_json(kernel, "POST", prefix, {**fence, **registration})
        require(registered["state"] == "REGISTERED" and registered["grant_id"] == grant
                and all(registered[key] == value for key, value in registration.items()), "Kernel source registration differs")
        save_json(directory, "source-registration.json", registered)
        source.runtime = ContainerRuntime(profile, directory, cli, deadline=deadline,
                                          deadline_utc=datetime.fromisoformat(registered["deadline_at"]).timestamp())
        deadline = source.runtime.deadline

        phase = "source-arm-start"
        _create_and_arm(source, reports["source"])
        source_owner = {**fence, "instance_id": profile.instance_id, "container_id": source.container_id}
        observed = {**source_owner, "image_id": IMAGE_ID, "profile_sha256": profile_sha}
        kernel_json(kernel, "POST", prefix + "/observe", {**observed, "state": "created"})
        require(source.runtime.start() == source.container_id, "Source start changed the owned container")
        source.runtime.install(_bootstrap(profile, source.container_id, grant, input_sha))
        save_json(directory, "source-readiness.json", ready(source.runtime))
        state = kernel_json(kernel, "POST", prefix + "/observe", {**observed, "state": "running"})
        require(state["state"] == "RUNNING" and state["deadline_at"] == registered["deadline_at"], "Wrong source observation")

        phase = "durable-pause"
        worker = DeerFlowWorker(kernel, ContainerThreads(source.runtime), MODEL)
        parent = worker.start(order)["run_id"]
        identity = _pause(kernel, worker, order, parent, deadline)
        pause = {field: value for field, value in identity.items() if field != "attempt_id"}
        summary.update(parent_run_id=parent, pause=identity)

        phase = "freeze-and-seal"
        target_profile = replace(profile, instance_id=str(uuid4()))
        target_profile_sha = ContainerRuntime._profile_digest(target_profile)
        frozen = kernel_json(kernel, "POST", prefix + "/checkpoint", {**source_owner, **pause,
                             "target_instance_id": target_profile.instance_id, "target_profile_sha256": target_profile_sha})
        require(frozen["state"] == "FROZEN" and all(frozen[key] == value for key, value in pause.items()), "Kernel pause failed to freeze")
        transport = CheckpointTransport(source.runtime)
        transport.quiesce(identity)
        manifest = sealed_manifest(_wait_for(deadline, transport.status, lambda value: value is not None,
                                             "Source did not seal its native pause"), identity)
        snapshot = transport.export_snapshot(manifest)
        require(len(snapshot) == manifest["bytes"] and sha256(snapshot) == manifest["sha256"], "Export differs from the sealed manifest")
        sealed = kernel_json(kernel, "POST", prefix + "/checkpoint-seal", {**source_owner,
                             "snapshot_sha256": manifest["sha256"], "snapshot_bytes": manifest["bytes"], "gateway_shutdown": True})
        require(sealed["state"] == "SEALED" and sealed["snapshot_sha256"] == manifest["sha256"]
                and sealed["snapshot_bytes"] == manifest["bytes"] and sealed["gateway_shutdown"] is True, "Kernel seal differs from source")
        save_json(directory, "sealed-checkpoint.json", sealed)
        summary["snapshot"] = {"sha256": manifest["sha256"], "bytes": manifest["bytes"]}

        phase = "source-retirement"
        _cleanup_generation(source, "checkpoint_replaced", reports["source"])
        require_retirement(source.receipt, attempt_id=attempt_id, instance_id=profile.instance_id, container_id=source.container_id)
        require(source.acknowledged and source.absent and reports["source"].get("watchdog_exit_code") == 0,
                "Source retirement requires independently verified watchdog cleanup")
        save_json(directory, "source-retirement.json", reports["source"])

        phase = "target-arm-restore"
        target = Generation(source.runtime.for_replacement(target_profile, sealed))
        _create_and_arm(target, reports["target"])
        require(target.runtime.start() == target.container_id, "Target start changed the owned container")
        transport = CheckpointTransport(target.runtime)
        require(transport.restore(manifest, snapshot) == manifest, "Target byte receipt differs from source")
        del snapshot
        target_bootstrap = _bootstrap(target_profile, target.container_id, grant, input_sha)
        target.runtime.install(target_bootstrap)
        save_json(directory, "target-readiness.json", ready(target.runtime))
        proof = transport.native_proof(manifest)
        gateway = ObservedThreads(target.runtime)
        require(gateway.pending_input(attempt_id) == (pause["checkpoint_id"], pause["interrupt_id"])
                and gateway.get_run(attempt_id, parent)["status"] == "waiting_for_input", "Native target does not expose the paused parent")
        body = replacement_payload(source_owner, target.container_id, manifest, source_absent=source.absent,
                                   native_proof=proof, bootstrap_sha256=digest(canonical(target_bootstrap)))
        save_json(directory, "target-native-proof.json", proof)

        phase = "kernel-replace"
        restored = kernel_json(kernel, "POST", prefix + "/replace", body)
        current = kernel_json(kernel, "GET", f"/api/v1/attempts/{attempt_id}")["deerflow_container"]
        require(restored["state"] == "RESTORED" and current["state"] == "RUNNING" and current["grant_id"] == grant
                and current["deadline_at"] == registered["deadline_at"] and current["instance_id"] == target_profile.instance_id
                and current["container_id"] == target.container_id and current["profile_sha256"] == target_profile_sha,
                "Kernel replacement reservation changed owner, grant, or deadline")
        save_json(directory, "kernel-replacement.json", restored)

        phase = "continuation"
        resume_grant = _grant(kernel, order, "resume", {"parent_run_id": parent, "checkpoint_id": pause["checkpoint_id"],
                              "interrupt_id": pause["interrupt_id"], "model_name": MODEL, "reply_sha256": digest("continue")})
        summary["resume_grant_id"] = resume_grant
        worker = DeerFlowWorker(kernel, gateway, MODEL)
        resume_args = (order, parent, pause["checkpoint_id"], pause["interrupt_id"], "continue")
        child = worker.resume_checkpoint(*resume_args)["run_id"]
        require(child != parent and worker.resume_checkpoint(*resume_args)["run_id"] == child
                and gateway.continuation_posts == 1, "Expected one native continuation POST and the same child on replay")
        summary.update(child_run_id=child, continuation_posts=gateway.continuation_posts)

        def succeeded(run):
            require(run["status"] in ("pending", "running", "success"), "Resumed child did not succeed")
            return run["status"] == "success"

        _wait_for(deadline, lambda: worker.poll(order, child), succeeded, "Resumed child deadline elapsed")
        phase = "artifacts-and-review-protocol"
        result = worker.submit_receipt(order, child)
        require(result["status"] == "SUBMITTED", "Kernel did not save the completed child")
        save_json(directory, "kernel-result.json", result)
        summary["artifacts"] = verify_artifacts(directory, order, child, result, EXPECTED_FILES, input_sha, grant)
        lineage = _verify_lineage(order, identity, child, resume_grant)
        run_artifact = json.loads(Path(summary["artifacts"]["deerflow-run.json"]["path"]).read_bytes())
        require(run_artifact["continuation_chain"] == [lineage["continuation"]]
                and [run["run_id"] for run in run_artifact["prior_runs"]] == [parent], "Saved Run artifact omitted the parent lineage")
        save_json(directory, "kernel-lineage.json", lineage)
        save_json(directory, "synthetic-review-protocol.json", verify_review_protocol(kernel, order, child, result))

        phase = "target-cleanup"
        _cleanup_generation(target, "success", reports["target"])
        _require_watchdog_receipt(target.receipt, attempt_id=attempt_id, instance_id=target_profile.instance_id,
                                  container_id=target.container_id, reason="success")
        require(target.acknowledged and target.absent and reports["target"].get("watchdog_exit_code") == 0,
                "Target cleanup requires independently verified watchdog cleanup")
        closure = _kernel_close(kernel, order, fence, (source, target))
        require(closure["instance_id"] == target_profile.instance_id and closure["container_id"] == target.container_id
                and closure["run_id"] == child and closure["kernel_lease"] == "CLOSED"
                and closure["grant_status"] == {grant: "REVOKED", resume_grant: "REVOKED"},
                "Kernel did not close the target lease and both scoped grants")
        save_json(directory, "kernel-closure.json", closure)
        summary["kernel_cleanup"] = closure

        phase = "post-removal-replay"
        worker.gateway = RemovedGateway()
        require(worker.submit_receipt(order, child) == result and len(Store().list("host_results")) == 1
                and len(Store().list("attempts")) == 1, "Replay after removal differs from the one saved result")
        summary.update(status="PASSED", post_removal_replay="IDENTICAL_WITHOUT_GATEWAY")
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        summary["phase"] = phase
        order = order or owned.get("order")
        if order is not None:
            fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
            if summary.get("status") != "PASSED":
                try:
                    summary["failure_authority_revocation"] = _revoke_probe_authority(kernel, order)
                except Exception as error:
                    summary["authority_revocation_error"] = {"type": type(error).__name__, "message": str(error)}
        for name, generation in (("target", target), ("source", source)):
            if generation is not None:
                try:
                    _cleanup_generation(generation, "cancel", reports[name])
                except Exception as error:
                    reports[name]["error"] = {"type": type(error).__name__, "message": str(error)}
        if order is not None and fence is not None and closure is None:
            try:
                result = _kernel_close(kernel, order, fence, (source, target))
                if result is not None:
                    summary["kernel_cleanup"] = result
            except Exception as error:
                summary["kernel_cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
        if (any("error" in report for report in reports.values()) or "kernel_cleanup_error" in summary
                or "authority_revocation_error" in summary):
            summary["status"] = "FAILED"


def run_probe(name):
    require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the verified direct Python 3.12.14 base interpreter")
    require(SITE_PACKAGES.is_dir(), "Project site-packages are unavailable")
    site.addsitedir(str(SITE_PACKAGES))
    require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name), "Invalid new evidence directory name")
    require(EVIDENCE.is_dir() and EVIDENCE.resolve() == EVIDENCE, "Evidence root must stay inside the project")
    directory = EVIDENCE / name
    directory.mkdir(mode=0o700, exist_ok=False)
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_AUTH_REQUIRED="0", CEO_AGENT_SCHEDULER_INTERVAL="300",
                      CEO_AGENT_LEDGER=str(directory / "provider-ledger.json"), CEO_AGENT_MAX_REQUESTS="0",
                      CEO_AGENT_MAX_TOKENS="0", PYTHON_DOTENV_DISABLED="1")
    summary = {"status": "FAILED", "phase": "isolated-kernel", "review_note": "未经人工抽验", "image_id": IMAGE_ID,
               "release_metadata_source": str(RELEASE_EVIDENCE), "external_provider_requests": 0,
               "independent_review_performed": False, "cleanups": {"source": {}, "target": {}}}
    deadline = monotonic() + 300
    try:
        with kernel_api(directory) as kernel:
            exercise(kernel, directory, deadline, summary)
    except Exception as error:
        summary["status"] = "FAILED"
        summary.setdefault("error", {"phase": summary["phase"], "type": type(error).__name__, "message": str(error)})
    save_json(directory, "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "PASSED" else 1


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2, "Expected exactly one new evidence directory name")
        result = run_probe(sys.argv[1])
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        result = 1
    raise SystemExit(result)
