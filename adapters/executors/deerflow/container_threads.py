"""Carry DeerFlow thread requests over the owned container's stdio bridge."""

from base64 import b64decode
import json

from adapters.executors.deerflow import container_checkpoint_io as checkpoint_io
from adapters.executors.deerflow.container_checkpoint import CheckpointError
from adapters.executors.deerflow.container_checkpoint_transport import CheckpointTransport, _accepted, _manifest_for
from adapters.executors.deerflow.container_runtime import ContainerRuntime, ContainerRuntimeError
from adapters.executors.deerflow.threads import MAX_JSON_RESPONSE_BYTES, DeerFlowThreads, _is_uuid, _run_receipt
from packages.contracts.deerflow import current_deerflow_run
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from packages.contracts.deerflow_report import report_policy_sha256, report_source_seal


_HOST_SEND = "continuation-host-send-started.json"
_HOST_CHILD = "continuation-host-child.json"
_UNKNOWN_SEND = "Container continuation cannot be resent without a confirmed child Run"
_PAUSE_FIELDS = ("parent_run_id", "checkpoint_id", "interrupt_id")


class ContainerThreads(DeerFlowThreads):
    def __init__(self, runtime: ContainerRuntime):
        self.runtime = runtime

    def owned_container(self):
        """Read back the running container from the host's persisted creation intent."""
        if not isinstance(self.runtime, ContainerRuntime):
            raise ContainerRuntimeError("Expected a dedicated container runtime")
        self.runtime._require_intent()
        container_id, document = self.runtime._container()
        state = document["State"]
        if state["Status"] != "running" or state["Running"] is not True:
            raise ContainerRuntimeError("Owned Docker container is not running")
        profile = self.runtime.profile
        frozen = {"image_id": profile.image_id, "create_args": profile.create_args(),
                  "image_env": sorted(profile.image_env)}
        return {"attempt_id": profile.attempt_id, "instance_id": profile.instance_id,
                "container_id": container_id, "image_id": profile.image_id,
                "profile_sha256": digest(canonical(frozen))}

    def _restored_resume_binding(self, order, current, candidate):
        owned = self.owned_container()
        registered = current.get("deerflow_container") or {}
        checkpoint = current.get("deerflow_checkpoint") or {}
        source = checkpoint.get("source") or {}
        replacement = checkpoint.get("replacement_proof") or {}
        attempt_id = order.attempt_id
        if (self.runtime.directory.name != "replacement" or current.get("attempt_id") != attempt_id
                or current.get("task_id") != order.task_id or current.get("status") != "RUNNING"
                or any(current.get(field) != getattr(order, field) for field in ("lease_id", "fencing_token"))
                or current.get("host_identity") != order.identity.model_dump()
                or registered.get("scope") != "dedicated_linux_gateway_container" or registered.get("state") != "RUNNING"
                or owned["attempt_id"] != attempt_id or any(registered.get(field) != value for field, value in owned.items())):
            raise PermissionError("Continuation requires the owned replacement generation")
        if (checkpoint.get("state") != "RESTORED" or checkpoint.get("gateway_shutdown") is not True
                or checkpoint.get("target_instance_id") != owned["instance_id"]
                or checkpoint.get("target_profile_sha256") != owned["profile_sha256"]
                or source.get("instance_id") == owned["instance_id"] or source.get("container_id") == owned["container_id"]
                or replacement.get("instance_id") != source.get("instance_id")
                or replacement.get("container_id") != source.get("container_id")
                or replacement.get("target_container_id") != owned["container_id"]
                or replacement.get("snapshot_sha256") != checkpoint.get("snapshot_sha256")
                or replacement.get("source_absent") is not True or replacement.get("restore_verified") is not True
                or current_deerflow_run(current) != candidate["parent_run_id"]
                or current.get("deerflow_gateway_status") != "waiting_for_input"
                or current.get("deerflow_terminal_event_seen") is not True
                or current.get("deerflow_event_cursor") != checkpoint.get("journal_high_water")
                or any(checkpoint.get(field) != candidate[field] for field in _PAUSE_FIELDS)):
            raise PermissionError("Continuation requires the first pause on the owned restored container")

        pending = current.get("deerflow_resume_pending") or {}
        resume_grant = pending.get("grant_id")
        expected = {field: value for field, value in candidate.items() if field != "attempt_id"}
        report = order.task_input.get("deerflow_execution_manifest", {}).get("snapshot", {}).get(
            "egress_policy_sha256") == report_policy_sha256()
        mode = "report-broker" if report else "checkpoint-sales-fixture"
        model = "deepseek-v4-pro" if report else "offline-checkpoint-sales"
        if (candidate["attempt_id"] != attempt_id or candidate["model_name"] != model
                or current.get("model") != candidate["model_name"] or not _is_uuid(resume_grant)
                or pending != {**expected, "grant_id": resume_grant}):
            raise PermissionError("Continuation differs from the current Kernel reservation")

        boot = self.runtime._installed_bootstrap()
        grant = current.get("deerflow_grant_id")
        if not _is_uuid(grant) or registered.get("grant_id") != grant:
            raise PermissionError("Continuation requires its original dispatch grant")
        context = order.task_input.get("deerflow_context") or {}
        snapshot = context.get("snapshot")
        if (not isinstance(snapshot, dict) or context.get("sha256") != digest(canonical(snapshot))
                or current.get("deerflow_context_sha256") != context["sha256"]
                or not isinstance(snapshot.get("output_policy"), dict) or not snapshot["output_policy"]
                or current.get("deerflow_output_policy") != snapshot["output_policy"]):
            raise PermissionError("Continuation requires its frozen WorkOrder output policy")
        prompt_hash = digest(dispatch_prompt(order.task_input, grant))
        if (boot is None or boot.get("mode") != mode
                or any(boot.get(field) != owned[field] for field in ("attempt_id", "instance_id", "container_id"))
                or boot.get("grant_id") != grant or boot.get("prompt_sha256") != prompt_hash
                or current.get("deerflow_input_sha256") != prompt_hash
                or boot.get("files") != snapshot["output_policy"]):
            raise PermissionError("Continuation differs from its original dispatch bootstrap")
        identity = {"attempt_id": attempt_id, **{key: checkpoint[key] for key in (*_PAUSE_FIELDS, "journal_high_water")}}
        manifest = _manifest_for({"identity": identity, "sha256": checkpoint["snapshot_sha256"],
                                  "bytes": checkpoint["snapshot_bytes"]}, attempt_id)
        marker = {"state": "SEND_STARTED", **owned, "bootstrap_sha256": digest(canonical(boot)),
                  "checkpoint_sha256": digest(canonical(manifest)), "candidate_sha256": digest(canonical(candidate)),
                  "resume_grant_id": resume_grant}
        if report:
            seal = report_source_seal(attempt_id, grant, current["dedicated_deadline"]["deadline_at"], checkpoint)
            if checkpoint.get("report_source_seal_sha256") != seal:
                raise PermissionError("Continuation requires the original report source seal")
            marker["report_source_seal_sha256"] = seal
        return manifest, marker

    def _recover_restored_child(self, send_path, child_path, marker, candidate):
        if not checkpoint_io._exists(child_path):
            raise ContainerRuntimeError(_UNKNOWN_SEND)
        if checkpoint_io._read_record(send_path) != marker:
            raise ContainerRuntimeError("Container continuation send binding changed")
        child = checkpoint_io._read_record(child_path)
        if (not isinstance(child, dict) or set(child) != {"send_sha256", "run_id"}
                or child["send_sha256"] != digest(canonical(marker)) or not _is_uuid(child["run_id"])
                or child["run_id"] == candidate["parent_run_id"]):
            raise ContainerRuntimeError("Invalid container continuation child binding")
        attempt_id = candidate["attempt_id"]
        response = self._request("GET", f"/api/threads/{attempt_id}/runs/{child['run_id']}")
        run = _run_receipt(response, attempt_id, child["run_id"])
        expected = {"ceo_parent_run_id": candidate["parent_run_id"], "ceo_checkpoint_id": candidate["checkpoint_id"],
                    "ceo_continuation_key": candidate["key"]}
        if any(response["metadata"].get(field) != value for field, value in expected.items()):
            raise ContainerRuntimeError("Container continuation child lineage changed")
        return run

    def submit_restored_resume(self, order, current, candidate, reply):
        """Send an authorized restored continuation once or recover its known child by GET."""
        if not isinstance(reply, str) or digest(reply) != candidate["reply_sha256"]:
            raise PermissionError("Continuation reply differs from the Kernel reservation")
        manifest, marker = self._restored_resume_binding(order, current, candidate)
        directory = checkpoint_io._directory(self.runtime.directory)
        send_path, child_path = directory / _HOST_SEND, directory / _HOST_CHILD
        if checkpoint_io._exists(send_path):
            return self._recover_restored_child(send_path, child_path, marker, candidate)
        if checkpoint_io._exists(child_path):
            raise ContainerRuntimeError("Container continuation child has no send binding")

        transport = CheckpointTransport(self.runtime)
        proof = transport.native_proof(manifest)
        if (proof is None or proof["bootstrap_sha256"] != marker["bootstrap_sha256"]
                or proof.get("report_source_seal_sha256") != marker.get("report_source_seal_sha256")):
            raise ContainerRuntimeError("Native checkpoint restore is not verified")
        transport._execute(marker["container_id"], "continuation-permit", _accepted,
                           {"bootstrap_sha256": marker["bootstrap_sha256"], "candidate": candidate})
        try:
            checkpoint_io._write_record(send_path, marker)
        except CheckpointError:
            if checkpoint_io._exists(send_path):
                return self._recover_restored_child(send_path, child_path, marker, candidate)
            raise ContainerRuntimeError("Could not persist the container continuation send binding") from None
        try:
            run = super().submit_resume(candidate["attempt_id"], candidate["parent_run_id"], candidate["checkpoint_id"],
                                        candidate["interrupt_id"], reply, candidate["model_name"], candidate["key"])
            checkpoint_io._write_record(child_path, {"send_sha256": digest(canonical(marker)), "run_id": run["run_id"]})
        except Exception:
            raise ContainerRuntimeError(_UNKNOWN_SEND) from None
        return run

    def _request(self, method, path, body=None, *, headers=None, status_only=False, byte_limit=None):
        response = self.runtime.request(method, path, {"Content-Type": "application/json", **(headers or {})}, body)
        status = response["status"]
        if status not in ((202, 204) if status_only else (200, 201)):
            raise RuntimeError(f"DeerFlow HTTP {status}")
        if status_only and byte_limit is None:
            return status
        data = b64decode(response["body_base64"], validate=True)
        if byte_limit is not None:
            if len(data) > byte_limit:
                raise ValueError("Artifact exceeds its recorded byte length")
            return data
        if len(data) > MAX_JSON_RESPONSE_BYTES:
            raise ValueError("DeerFlow JSON response exceeds the transport byte limit")
        return json.loads(data)
