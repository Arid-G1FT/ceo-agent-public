"""Worker continuation delivery with synthetic Kernel and container transport."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from adapters.executors.deerflow.container_profile import ContainerProfile
from adapters.executors.deerflow.container_runtime import ContainerRuntime, ContainerRuntimeError
from adapters.executors.deerflow.container_threads import ContainerThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from packages.contracts.deerflow_context import (
    LINUX_CONTAINER_TOOL, canonical, digest, dispatch_prompt, freeze_context, freeze_execution_manifest,
)
from packages.contracts.v2 import WorkOrder
from tests.test_deerflow_container_checkpoint_transport import CONTAINER, FakeRuntime, _proof
from tests.test_deerflow_container_manifest import execution_manifest
from tests.test_deerflow_container_threads import json_reply


MODEL = "offline-checkpoint-sales"
PROMPT = "Summarize the synthetic regional work."
REPLY = "Proceed with the synthetic North scope."
SEND_FILE = "continuation-host-send-started.json"
CHILD_FILE = "continuation-host-child.json"


def kernel_reply(status, value):
    return SimpleNamespace(status_code=status, json=lambda: deepcopy(value))


class Kernel:
    base_url = "http://127.0.0.1"

    def __init__(self, attempt, candidate, child, events):
        self.attempt, self.candidate, self.child, self.events = attempt, candidate, child, events
        self.approved = True
        self.fail_bind = False

    def get(self, path, *, follow_redirects=False):
        assert path == f"/api/v1/attempts/{self.attempt['attempt_id']}" and not follow_redirects
        return kernel_reply(200, self.attempt)

    def post(self, path, *, json, follow_redirects=False):
        attempt = self.attempt
        prefix = f"/api/v2/host/attempts/{attempt['attempt_id']}"
        assert not follow_redirects
        assert {name: json[name] for name in ("identity", "lease_id", "fencing_token", "instance_id", "container_id")} == {
            "identity": attempt["host_identity"], "lease_id": attempt["lease_id"], "fencing_token": attempt["fencing_token"],
            "instance_id": attempt["deerflow_container"]["instance_id"], "container_id": CONTAINER}
        if path == prefix + "/deerflow-resume":
            phase = json["phase"]
            expected = {key: self.candidate[key] for key in ("checkpoint_id", "interrupt_id", "reply_sha256", "model_name")}
            assert {key: json[key] for key in expected} == expected and json["run_id"] == self.candidate["parent_run_id"]
            self.events.append(phase)
            if not self.approved:
                return kernel_reply(403, {})
            if attempt.get("deerflow_current_run_id") == self.child:
                return kernel_reply(200, {"status": "bound", "run_id": self.child})
            if phase == "check" and not attempt.get("deerflow_resume_pending"):
                return kernel_reply(200, {"status": "unreserved"})
            if phase == "reserve" and not attempt.get("deerflow_resume_pending"):
                attempt["deerflow_resume_pending"] = {key: value for key, value in self.candidate.items() if key != "attempt_id"}
                attempt["deerflow_resume_pending"]["grant_id"] = str(uuid4())
            return kernel_reply(200, {"status": "reserved", "key": self.candidate["key"]})
        assert path == prefix + "/deerflow-resume-binding"
        assert (json["run_id"], json["key"], json["child_run_id"]) == (self.candidate["parent_run_id"], self.candidate["key"], self.child)
        self.events.append("bind")
        if self.fail_bind:
            self.fail_bind = False
            return kernel_reply(503, {})
        attempt["deerflow_current_run_id"] = self.child
        attempt["deerflow_resume_pending"] = None
        return kernel_reply(200, {"status": "RUNNING", "run_id": self.child})


class Runtime(FakeRuntime):
    def __init__(self, directory, profile, bootstrap, native_manifest, candidate, child, events):
        super().__init__(profile.attempt_id, bootstrap)
        self.directory, self.profile = directory, profile
        self.candidate, self.child, self.events = candidate, child, events
        self.outputs = {"checkpoint-native-proof": {"proof": _proof(self, native_manifest)},
                        "continuation-permit": {"accepted": True}}
        self.lose_ack = False
        self.child_exists = False
        self.forge_child_metadata = False
        self.marker_at_post = None

    def _require_intent(self):
        pass

    def _container(self):
        return CONTAINER, {"State": {"Status": "running", "Running": True}}

    def _exec(self, mode, payload=None, **options):
        self.events.append(mode)
        if mode == "continuation-permit":
            assert payload == {"bootstrap_sha256": digest(canonical(self.bootstrap)), "candidate": self.candidate}
        return super()._exec(mode, payload, **options)

    def _run(self, run, status, metadata):
        return {"run_id": run, "thread_id": self.profile.attempt_id, "status": status, "metadata": metadata,
                "llm_call_count": 1, "total_input_tokens": 5, "total_output_tokens": 2, "total_tokens": 7}

    def request(self, method, path, headers, body):
        candidate = self.candidate
        attempt = self.profile.attempt_id
        parent = candidate["parent_run_id"]
        thread = f"/api/threads/{attempt}"
        marker = {"ceo_agent_attempt_id": attempt}
        lineage = {**marker, "ceo_parent_run_id": parent, "ceo_checkpoint_id": candidate["checkpoint_id"],
                   "ceo_continuation_key": candidate["key"]}
        if (method, path) == ("GET", thread):
            return json_reply({"thread_id": attempt, "created_at": "synthetic", "metadata": marker})
        if (method, path) == ("GET", thread + "/state"):
            return json_reply({"checkpoint_id": candidate["checkpoint_id"], "tasks": [{"interrupts": [{
                "id": candidate["interrupt_id"], "value": {"kind": "synthetic_scope"}}]}]})
        if (method, path) == ("GET", thread + f"/runs/{parent}"):
            return json_reply(self._run(parent, "waiting_for_input", marker))
        if method == "GET" and path.startswith(thread + f"/runs/{parent}/events?"):
            return json_reply([])
        if (method, path) == ("POST", thread + "/runs"):
            self.events.append("post-resume")
            send = self.directory / SEND_FILE
            self.marker_at_post = send.read_text(encoding="utf-8") if send.exists() else None
            self.child_exists = True
            assert headers["Idempotency-Key"] == candidate["key"] and body["metadata"] == lineage
            assert body["command"] == {"resume": {candidate["interrupt_id"]: REPLY}}
            if self.lose_ack:
                raise TimeoutError("synthetic reply lost")
            return json_reply(self._run(self.child, "running", lineage), 201)
        assert (method, path) == ("GET", thread + f"/runs/{self.child}") and self.child_exists
        self.events.append("get-child")
        if self.forge_child_metadata:
            lineage["ceo_continuation_key"] = str(uuid4())
        return json_reply(self._run(self.child, "running", lineage))


@pytest.fixture
def restored(tmp_path):
    attempt_id, parent, checkpoint, instance, grant, child, key, source = (str(uuid4()) for _ in range(8))
    expiry = datetime.now(UTC) + timedelta(minutes=5)
    limits = {"brief.md": 512, "sales.csv": 128}
    release = freeze_execution_manifest(execution_manifest())
    order = WorkOrder(attempt_id=attempt_id, project_id=str(uuid4()), task_id=str(uuid4()), node_id=str(uuid4()),
                      identity={"harness": "test", "agent_id": "continuation-fixture", "provider_session_id": str(uuid4())},
                      lease_id=str(uuid4()), fencing_token=str(uuid4()), lease_expires_at=expiry,
                      responsibility={"contract_id": str(uuid4()), "version": 1, "scope": "synthetic sales brief",
                                      "non_goals": [], "acceptance_criteria": [], "permissions": ["deerflow"]},
                      task_input={"title": "Synthetic sales brief", "description": PROMPT, "constraints": [],
                                  "deerflow_execution_manifest": release, "deerflow_output_files": list(limits),
                                  "deerflow_output_limits": limits})
    capability = {"model": MODEL, "tools": [LINUX_CONTAINER_TOOL], "permission_gaps": []}
    frozen = freeze_context(order.model_dump(mode="json"), capability, [])
    order.task_input["deerflow_context"] = frozen
    prompt_hash = digest(dispatch_prompt(order.task_input, grant))
    files = frozen["snapshot"]["output_policy"]
    bootstrap = {"attempt_id": attempt_id, "instance_id": instance, "container_id": CONTAINER,
                 "grant_id": grant, "prompt_sha256": prompt_hash, "files": deepcopy(files),
                 "mode": "checkpoint-sales-fixture"}
    profile = ContainerProfile(release["snapshot"]["image_id"], attempt_id, instance)
    profile_hash = ContainerRuntime._profile_digest(profile)
    pause = {"parent_run_id": parent, "checkpoint_id": checkpoint, "interrupt_id": uuid4().hex,
             "journal_high_water": 8}
    manifest = {"identity": {"attempt_id": attempt_id, **pause}, "sha256": "f" * 64, "bytes": 4096}
    candidate = {"attempt_id": attempt_id, "parent_run_id": parent, "checkpoint_id": checkpoint,
                 "interrupt_id": pause["interrupt_id"], "reply_sha256": digest(REPLY), "model_name": MODEL, "key": key}
    source_owner = {"instance_id": source, "container_id": "b" * 64, "profile_sha256": "c" * 64}
    replacement = {"instance_id": source, "container_id": source_owner["container_id"],
                   "target_container_id": CONTAINER, "snapshot_sha256": manifest["sha256"],
                   "source_absent": True, "restore_verified": True}
    record = {**pause, "state": "RESTORED", "source": source_owner, "target_instance_id": instance,
              "target_profile_sha256": profile_hash, "snapshot_sha256": manifest["sha256"],
              "snapshot_bytes": manifest["bytes"], "replacement_proof": replacement, "gateway_shutdown": True}
    attempt = {"attempt_id": attempt_id, "task_id": order.task_id, "status": "RUNNING", "provider": "host",
               "host_identity": order.identity.model_dump(), "lease_id": order.lease_id, "fencing_token": order.fencing_token,
               "lease_expires_at": expiry.isoformat(), "model": MODEL, "deerflow_run_id": parent,
               "deerflow_event_cursor": pause["journal_high_water"], "deerflow_gateway_status": "waiting_for_input",
               "deerflow_terminal_event_seen": True, "deerflow_checkpoint": record, "deerflow_grant_id": grant,
               "deerflow_context_sha256": frozen["sha256"], "deerflow_input_sha256": prompt_hash,
               "deerflow_output_policy": deepcopy(files),
               "deerflow_container": {"attempt_id": attempt_id, "instance_id": instance, "container_id": CONTAINER,
                                      "profile_sha256": profile_hash, "image_id": profile.image_id, "state": "RUNNING",
                                      "context_manifest_sha256": frozen["sha256"], "execution_manifest_sha256": release["sha256"],
                                      "profile_template_sha256": release["snapshot"]["profile_template_sha256"],
                                      "grant_id": grant, "scope": "dedicated_linux_gateway_container"}}
    directory = tmp_path / "replacement"
    directory.mkdir()
    events = []
    kernel = Kernel(attempt, candidate, child, events)
    runtime = Runtime(directory, profile, bootstrap, manifest, candidate, child, events)
    return SimpleNamespace(kernel=kernel, runtime=runtime, order=order, candidate=candidate, child=child, events=events)


def resume(case):
    candidate = case.candidate
    worker = DeerFlowWorker(case.kernel, ContainerThreads(case.runtime), MODEL)
    return worker.resume_checkpoint(case.order, candidate["parent_run_id"], candidate["checkpoint_id"],
                                    candidate["interrupt_id"], REPLY)


def test_resume_verifies_native_restore_installs_permit_then_writes_gate_before_post(restored):
    run = resume(restored)
    assert run["run_id"] == restored.child and run["status"] == "running"
    assert restored.events == ["check", "reserve", "checkpoint-native-proof", "continuation-permit", "post-resume", "bind"]
    mark = json.loads(restored.runtime.marker_at_post)
    assert mark["state"] == "SEND_STARTED"
    assert REPLY not in restored.runtime.marker_at_post
    assert all(REPLY not in path.read_text(encoding="utf-8") for path in restored.runtime.directory.glob("*.json"))
    assert resume(restored) == run
    assert restored.events[-2:] == ["check", "get-child"]


def test_denied_kernel_approval_never_reads_proof_or_installs_permit(restored):
    restored.kernel.approved = False
    with pytest.raises(RuntimeError, match="403"):
        resume(restored)
    assert restored.events == ["check"] and not list(restored.runtime.directory.iterdir())


@pytest.mark.parametrize("drift", ["not-restored", "sealed-digest", "bootstrap-grant", "pending-reply"])
def test_resume_rejects_checkpoint_bootstrap_or_pending_record_drift(restored, drift):
    attempt = restored.kernel.attempt
    if drift == "not-restored":
        attempt["deerflow_checkpoint"]["state"] = "SEALED"
    elif drift == "sealed-digest":
        restored.runtime.outputs["checkpoint-native-proof"]["proof"]["snapshot_sha256"] = "e" * 64
    elif drift == "bootstrap-grant":
        restored.runtime.bootstrap["grant_id"] = str(uuid4())
    else:
        attempt["deerflow_resume_pending"] = {k: v for k, v in restored.candidate.items() if k != "attempt_id"}
        attempt["deerflow_resume_pending"].update(grant_id=str(uuid4()), reply_sha256="0" * 64)
    with pytest.raises((ValueError, PermissionError, ContainerRuntimeError)):
        resume(restored)
    assert "continuation-permit" not in restored.events and "post-resume" not in restored.events
    assert not (restored.runtime.directory / SEND_FILE).exists()


@pytest.mark.parametrize("drift", ["missing-input", "missing-policy", "policy-differs-from-source"])
def test_resume_requires_frozen_dispatch_input_and_output_policy_before_permit(restored, drift):
    attempt = restored.kernel.attempt
    if drift == "missing-input":
        del attempt["deerflow_input_sha256"]
    elif drift == "missing-policy":
        del attempt["deerflow_output_policy"]
    else:
        altered = deepcopy(attempt["deerflow_output_policy"])
        altered["brief.md"]["max_bytes"] += 1
        attempt["deerflow_output_policy"] = deepcopy(altered)
        restored.runtime.bootstrap["files"] = altered
        proof = restored.runtime.outputs["checkpoint-native-proof"]["proof"]
        proof["bootstrap_sha256"] = digest(canonical(restored.runtime.bootstrap))
        assert altered != restored.order.task_input["deerflow_context"]["snapshot"]["output_policy"]

    with pytest.raises(PermissionError):
        resume(restored)
    for event in ("checkpoint-native-proof", "continuation-permit", "post-resume", "bind"):
        assert event not in restored.events
    assert not (restored.runtime.directory / SEND_FILE).exists()


def test_unknown_child_after_lost_ack_reopens_without_reposting(restored):
    restored.runtime.lose_ack = True
    with pytest.raises((TimeoutError, ContainerRuntimeError)):
        resume(restored)
    assert (restored.runtime.directory / SEND_FILE).is_file()
    assert not (restored.runtime.directory / CHILD_FILE).exists()
    restored.runtime.lose_ack = False
    with pytest.raises(ContainerRuntimeError, match="cannot be resent"):
        resume(restored)
    assert restored.events.count("post-resume") == 1 and "bind" not in restored.events


def test_known_child_after_failed_kernel_binding_is_verified_by_get_then_bound(restored):
    restored.kernel.fail_bind = True
    with pytest.raises(RuntimeError, match="503"):
        resume(restored)
    assert (restored.runtime.directory / CHILD_FILE).is_file()
    assert resume(restored)["run_id"] == restored.child
    assert restored.events[-3:] == ["check", "get-child", "bind"]
    assert restored.events.count("post-resume") == 1


def test_known_child_recovery_verifies_native_lineage(restored):
    restored.kernel.fail_bind = True
    with pytest.raises(RuntimeError, match="503"):
        resume(restored)
    restored.runtime.forge_child_metadata = True
    with pytest.raises((ValueError, ContainerRuntimeError)):
        resume(restored)
    assert restored.events[-2:] == ["check", "get-child"]
    assert restored.events.count("post-resume") == 1 and restored.events.count("bind") == 1
