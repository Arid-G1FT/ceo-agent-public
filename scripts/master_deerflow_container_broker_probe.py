"""Verify one scoped text Run through the pinned official Gateway and Host Broker."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import site
import sys
from threading import Lock
from time import monotonic, sleep
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.master_deerflow_container_kernel_probe import RemovedGateway, kernel_json
from scripts.master_deerflow_container_probe import ready, require, save_json, sha256
from scripts.master_deerflow_container_restore_probe import (
    Generation, _cleanup_generation, _create_and_arm, _kernel_close, _require_watchdog_receipt,
    _revoke_probe_authority, verified_release,
)
from scripts.master_deerflow_l2_release_probe import EVIDENCE, HOST_PYTHON, IMAGE_ID, SITE_PACKAGES, _document, _image_profile, _regular_file
from scripts.master_deerflow_run import kernel_api


MODEL = "deepseek-v4-pro"
MARKER = "DF_SAMPLE_570392846127"
PROMPT = f"Return exactly {MARKER} as the entire answer. Use plain text and no extra characters."
_NAME = re.compile(r"[a-z][a-z0-9-]{0,79}")
_HASH = re.compile(r"[a-f0-9]{64}")
_LEDGER_KEYS = ("CEO_AGENT_LEDGER", "CEO_AGENT_MAX_REQUESTS", "CEO_AGENT_MAX_TOKENS")
_BOOKS = ("real-usage-ledger.json", "real-parallel-usage-ledger.json")


@contextmanager
def ledger_scope(directory, *, live=False):
    """Choose both authorized project books or create a fresh synthetic pair."""
    from adapters.executors.kimi_code import provider

    root = provider.ROOT
    previous = {key: os.environ.get(key) for key in _LEDGER_KEYS}
    directory = Path(directory).resolve(strict=True)
    actual_data = (root / "data").resolve()
    require(directory != root.resolve() and not directory.is_relative_to(actual_data),
            "Probe workspace cannot be the project accounting directory")
    try:
        if live:
            main, history = (actual_data / name for name in _BOOKS)
            configured = previous["CEO_AGENT_LEDGER"]
            require(configured is None or Path(configured).resolve() == main,
                    "Live Broker requires the existing main and history books")
            require(all(path.is_file() and not path.is_symlink() for path in (main, history)),
                    "Live Broker requires the existing main and history books")
            requests = min(80, int(previous["CEO_AGENT_MAX_REQUESTS"] or "80"))
            tokens = min(120000, int(previous["CEO_AGENT_MAX_TOKENS"] or "120000"))
            require(requests > 0 and tokens > 0, "Live Broker budget is disabled")
        else:
            synthetic = directory / "synthetic-provider"
            synthetic.mkdir(mode=0o700)
            data = synthetic / "data"
            data.mkdir(mode=0o700)
            blank = {"schema_version": "ceo-agent-real-usage/v1", "request_count": 0, "total_tokens": 0,
                     "reserved_tokens": 0, "cash_cost_cny": 0, "records": []}
            for name in _BOOKS:
                save_json(data, name, blank)
            provider.ROOT = synthetic
            main = data / _BOOKS[0]
            requests, tokens = 80, 120000
        os.environ.update(CEO_AGENT_LEDGER=str(main), CEO_AGENT_MAX_REQUESTS=str(requests), CEO_AGENT_MAX_TOKENS=str(tokens))
        yield main
    finally:
        provider.ROOT = root
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class OneTurnSender:
    """Limit this probe to the exact authorized body and one send attempt."""

    def __init__(self, sender, approved_body):
        self.sender, self.approved_body = sender, approved_body
        self.calls = 0
        self._lock = Lock()

    def __call__(self, body, *, deadline):
        if type(body) is not bytes or body != self.approved_body:
            raise ValueError("Broker request differs from the approved probe body")
        with self._lock:
            if self.calls:
                raise RuntimeError("The probe has already used its one send attempt")
            self.calls += 1
        return self.sender(body, deadline=deadline)


def verify_delivery(run, response_body, marker):
    from adapters.executors.deerflow.provider_broker import _document as decode, _response_body, _usage
    from packages.contracts.deerflow_inference import inference_policy

    try:
        require(isinstance(marker, str) and re.fullmatch(r"DF_SAMPLE_[0-9]{1,12}", marker), "Invalid probe marker")
        require(type(response_body) is bytes and 0 < len(response_body) <= inference_policy()["max_response_bytes"],
                "Missing delivered Broker response")
        response = decode(response_body)
        usage = _usage(response.get("usage"))
        require(usage is not None and _response_body(response, usage) == response_body,
                "Delivered Broker response or usage is invalid")
        text = response["choices"][0]["message"]["content"]
        require(text == marker, "Broker response differs from the approved probe marker")
        expected = {"llm_call_count": 1, "total_input_tokens": usage["prompt_tokens"],
                    "total_output_tokens": usage["completion_tokens"], "total_tokens": usage["total_tokens"]}
        require(run.get("status") == "success" and all(type(run.get(key)) is int and run[key] == value
                                                       for key, value in expected.items()),
                "Native Run counters differ from the delivered Provider usage")
    except (TypeError, ValueError, AttributeError, RecursionError):
        raise ValueError("Text Broker delivery verification failed") from None
    return {"response_sha256": sha256(response_body), "text_sha256": sha256(text.encode("utf-8")), "usage": usage}


def _read_evidence(path):
    with _regular_file(path, 256 * 1024) as (source, size):
        raw = source.read(size + 1)
    require(len(raw) == size, "Probe evidence changed during read")
    return _document(raw), sha256(raw)


def require_synthetic_pass(path, release_metadata_sha256):
    path = Path(path).absolute()
    require(path.name == "summary.json" and path.parent.parent == EVIDENCE.resolve()
            and not path.parent.is_symlink() and _HASH.fullmatch(release_metadata_sha256) is not None,
            "Expected an owned synthetic evidence directory")
    verdict, _ = _read_evidence(path)
    closure = verdict.get("kernel_cleanup")
    require(verdict.get("status") == "PASSED" and verdict.get("mode") == "synthetic" and verdict.get("image_id") == IMAGE_ID
            and not any(key == "error" or key.endswith("_error") for key in verdict)
            and verdict.get("release_metadata_sha256") == release_metadata_sha256
            and type(verdict.get("sender_calls")) is int and verdict["sender_calls"] == 1
            and type(verdict.get("external_provider_requests")) is int and verdict["external_provider_requests"] == 0
            and verdict.get("independent_absence") == "FULL_ID_VERIFIED"
            and verdict.get("post_removal_replay") == "IDENTICAL_WITHOUT_GATEWAY"
            and isinstance(closure, dict) and closure.get("kernel_lease") == "CLOSED",
            "Live probe requires a passed synthetic run of the same release")
    return verdict


def _verified_canary_scope(directory, verdict):
    receipt, receipt_hash = _read_evidence(Path(directory) / "secret-canary.json")
    checks = receipt.get("checks")
    require(receipt == verdict.get("secret_canary") and receipt_hash == verdict.get("secret_canary_sha256")
            and receipt.get("status") == "PASSED" and type(receipt.get("synthetic_credential_uses")) is int
            and receipt["synthetic_credential_uses"] == 1
            and all(receipt.get(key) == verdict.get(key) for key in
                    ("attempt_id", "run_id", "container_id", "release_metadata_sha256"))
            and isinstance(checks, dict) and set(checks) == {"env", "context", "log", "output", "image"}
            and all(isinstance(row, dict) and row.get("found") is False and type(row.get("checked")) is int
                    and row["checked"] > 0 for row in checks.values())
            and isinstance(receipt.get("canary_sha256"), str) and _HASH.fullmatch(receipt["canary_sha256"])
            and isinstance(receipt.get("manifest_sha256"), str) and _HASH.fullmatch(receipt["manifest_sha256"]),
            "Synthetic canary receipt is incomplete or belongs to another Run")
    return receipt


def _verified_synthetic_scope(path, release_sha256):
    verdict = require_synthetic_pass(path, release_sha256)
    directory = Path(path).parent
    closure, receipt_hash = _read_evidence(directory / "kernel-container-closure.json")
    _verify_closure(closure, verdict)
    cleanup = verdict.get("cleanup") or {}
    _require_watchdog_receipt(cleanup.get("watchdog_receipt"), attempt_id=verdict["attempt_id"],
                              instance_id=verdict["instance_id"], container_id=verdict["container_id"], reason="success")
    require(closure == verdict["kernel_cleanup"] and receipt_hash == verdict.get("kernel_cleanup_sha256")
            and cleanup.get("watchdog_acknowledged") is True and cleanup.get("watchdog_exit_code") == 0
            and cleanup.get("independent_absence") == "FULL_ID_VERIFIED",
            "Synthetic acceptance receipt differs from verified cleanup")
    _verified_canary_scope(directory, verdict)


def _fixture_sender(body, *, deadline):
    from adapters.executors.deerflow.provider_broker import ProviderResponse
    from packages.contracts.deerflow_context import canonical

    require(monotonic() < deadline, "Synthetic sender deadline elapsed")
    response = {"id": "chatcmpl-broker-probe-fixture", "object": "chat.completion", "created": 1, "model": MODEL,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": MARKER}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
    return ProviderResponse(200, canonical(response).encode("utf-8"))


@contextmanager
def _synthetic_credential(*, enabled=True):
    if not enabled:
        yield None, None
        return
    from scripts.deerflow_l2_canary import new_canary

    key = "CEO_AGENT_L2_SYNTHETIC_CREDENTIAL"
    require(key not in os.environ, "Synthetic credential environment is already occupied")
    canary = new_canary()
    os.environ[key] = canary.decode("ascii")
    def sender(body, *, deadline):
        require(type(body) is bytes and canary not in body and sender.canary_uses == 0
                and os.environ.get(key, "").encode("ascii") == canary,
                "Synthetic credential scope or approved body changed")
        sender.canary_uses += 1
        return _fixture_sender(body, deadline=deadline)
    sender.canary_uses = 0
    try:
        yield canary, sender
    finally:
        os.environ.pop(key, None)


def _claim(kernel, release, owned):
    from packages.contracts.deerflow_context import digest, freeze_execution_manifest
    from packages.contracts.deerflow_inference import inference_policy
    from packages.contracts.v2 import WorkOrder

    identity = {"harness": "workflow_worker", "agent_id": "container-text-broker-probe",
                "provider_session_id": str(uuid4())}
    actor = kernel_json(kernel, "POST", "/api/v2/host/capabilities", {
        "identity": identity, "model": MODEL, "tools": ["deerflow.dedicated_linux_container"],
        "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNAVAILABLE",
        "events": "PARTIAL", "workspace": "isolated text Broker probe", "permission_coverage": "PARTIAL",
        "permission_gaps": ["Synthetic work order scoped to one Broker turn."],
        "source_refs": ["scripts/master_deerflow_container_broker_probe.py"], "execution_manifest": release,
    })
    project = kernel_json(kernel, "POST", "/api/v1/projects", {
        "title": "Synthetic text Broker delivery", "goal": "Verify a single approved text response.",
    })
    task, = kernel_json(kernel, "POST", f"/api/v1/projects/{project['project_id']}/plan", {"tasks": [{
        "title": "Return a synthetic marker", "description": PROMPT, "permissions": ["deerflow"],
        "deerflow_context": "work-order/v1",
    }]})["tasks"]
    order = WorkOrder.model_validate(kernel_json(kernel, "POST", f"/api/v2/host/tasks/{task['task_id']}/claim", {
        "identity": identity, "capability_id": actor["capability_id"], "idempotency_key": "text-broker-probe-claim",
    }))
    owned["order"] = order
    context, pinned = (order.task_input[key] for key in ("deerflow_context", "deerflow_execution_manifest"))
    require(pinned == freeze_execution_manifest(release)
            and context["snapshot"]["execution_manifest_sha256"] == pinned["sha256"]
            and not context["snapshot"]["output_files"], "Kernel did not freeze the text-only release")
    policy = inference_policy()
    action = {"capability": "deerflow", "actions": ["run"], "resource_path": f"deerflow/{order.task_id}",
              "environment": "local", "params": {"model_name": MODEL, "prompt_sha256": digest(PROMPT),
                "deerflow_context_version": "work-order/v1", "deerflow_context_sha256": context["sha256"],
                "deerflow_execution_manifest_sha256": pinned["sha256"],
                "deerflow_inference": {key: policy[key] for key in ("provider", "model", "endpoint")}}}
    decision = kernel_json(kernel, "POST", "/api/v1/decisions", {"project_id": order.project_id,
                           "requested_action": action, "reason": "Approve one scoped synthetic text response."})
    decision_id = decision["decision_id"]
    kernel_json(kernel, "POST", f"/api/v1/decisions/{decision_id}/approve", {"approved_action": action})
    grant = kernel_json(kernel, "POST", "/api/v1/permissions/grants", {"node_id": order.node_id, "decision_id": decision_id})
    return order, context, pinned, grant["grant_id"]


def _verify_closure(closure, summary):
    from services.control_plane.host import fingerprint

    ids = {key: summary[key] for key in ("attempt_id", "instance_id", "container_id", "run_id")}
    require(all(isinstance(ids[key], str) and str(UUID(ids[key])) == ids[key]
                for key in ("attempt_id", "instance_id", "run_id"))
            and isinstance(ids["container_id"], str) and _HASH.fullmatch(ids["container_id"]),
            "Probe cleanup requires its full owned identity")
    proof = {"instance_id": ids["instance_id"], "container_id": ids["container_id"], "reason": "success",
             "container_absent": True, "container_exit_code": None, "observed_image_id": IMAGE_ID,
             "observed_profile_sha256": summary["profile_sha256"]}
    require(isinstance(closure, dict) and all(closure.get(key) == value for key, value in ids.items())
            and closure.get("proof_sha256") == fingerprint(proof) and closure.get("reason") == "success"
            and closure.get("container_absent") is True and closure.get("process_cleanup_status") == "CLEANED"
            and closure.get("kernel_lease") == "CLOSED" and closure.get("grant_status") == {summary["grant_id"]: "REVOKED"},
            "Kernel did not close the verified full-ID cleanup and scoped grant")


def _verify_artifacts(directory, order, run, result, summary):
    from services.control_plane.store import Store

    db = Store()
    attempt = db.get("attempts", order.attempt_id)
    require(result["status"] == "SUBMITTED" and attempt["trace_id"] == run["run_id"]
            and attempt["deerflow_terminal_event_seen"] is True and attempt["deerflow_gateway_status"] == "success"
            and db.get("tasks", order.task_id)["status"] == "UNVERIFIED", "Kernel did not save the unreviewed native result")
    usage = summary["delivery"]["usage"]
    require(result["usage"]["status"] == "OBSERVED"
            and (result["usage"]["input_tokens"], result["usage"]["output_tokens"])
            == (usage["prompt_tokens"], usage["completion_tokens"]), "Kernel receipt did not preserve observed usage")
    artifacts = [db.get("artifacts", item) for item in result["artifact_ids"]]
    evidence = [db.get("evidence", item) for item in result["evidence_ids"]]
    require([item["name"] for item in artifacts] == ["deerflow-run.json", "deerflow-output.txt"]
            and {item["artifact_id"] for item in evidence} == set(result["artifact_ids"])
            and all(item["attempt_id"] == order.attempt_id for item in evidence), "Unexpected owned text artifacts")
    out = {}
    for item in artifacts:
        path = Path(item["storage_path"]).resolve()
        require(path.is_relative_to(directory / "artifacts") and item["attempt_id"] == order.attempt_id,
                "Artifact is outside the isolated Attempt")
        with _regular_file(path, 65536) as (source, size):
            raw = source.read(size + 1)
        digest = sha256(raw)
        require(len(raw) == size and item["sha256"] == digest, "Kernel artifact digest differs")
        if item["name"] == "deerflow-run.json":
            bound = _document(raw)
            require(item["content_type"] == "application/json" and all(bound.get(key) == value for key, value in run.items())
                    and bound["context_sha256"] == summary["context_sha256"] and bound["input_sha256"] == summary["input_sha256"]
                    and bound["dispatch_grant_id"] == summary["grant_id"], "Run artifact differs from the approved binding")
        else:
            require(item["content_type"] == "text/plain" and digest == summary["delivery"]["text_sha256"],
                    "Native lead artifact differs from the delivered Provider text")
        out[item["name"]] = {"artifact_id": item["artifact_id"], "sha256": digest, "bytes": size}
    return out


def _verify_turn(order, request, approved_body, sender, summary):
    from adapters.executors.kimi_code import provider
    from packages.contracts.deerflow_inference import inference_policy_sha256, inference_turn_digest
    from services.control_plane.store import Store

    request_id, run = request["request_id"], summary["run_id"]
    body_hash = sha256(approved_body)
    event, = Store().list("provider_events", "request_id", request_id)
    expected = {"attempt_id": order.attempt_id, "run_id": run, "request_id": request_id, "body_sha256": body_hash,
                "turn_digest": inference_turn_digest(run, body_hash), "container_id": summary["container_id"],
                "instance_id": summary["instance_id"], "grant_id": summary["grant_id"],
                "egress_policy_sha256": inference_policy_sha256()}
    require(all(event.get(key) == value for key, value in expected.items()), "Kernel did not persist the exact Broker turn")
    record = provider.project_broker_record(request_id)
    usage = summary["delivery"]["usage"]
    require(sender.calls == 1 and record is not None and record["attempt_id"] == order.attempt_id
            and record["broker_send_state"] == "SEND_STARTED" and record["reconciliation_status"] == "SETTLED"
            and record["status"] == "SUCCEEDED" and record["process_started"] is True
            and (record["input_tokens"], record["output_tokens"], record["tokens"])
            == (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]),
            "Expected one Broker sender attempt and settled usage")
    return {**expected, "receipt_id": record["receipt_id"], "binding_sha256": record["binding_sha256"],
            "cash_reconciliation_status": record["cash_reconciliation_status"]}


def _replay_saved_result(worker, order, run_id, result):
    from services.control_plane.store import Store

    worker.gateway = RemovedGateway()
    replayed = worker.submit_receipt(order, run_id, expected_marker=MARKER)
    require(replayed == result and len(Store().list("host_results")) == 1
            and len(Store().list("attempts")) == 1, "Expected one exact saved Kernel result after removal")
    return replayed


def _recover_live_worker(kernel, gateway, order, run_id, *, claim_key="text-broker-probe-claim"):
    from adapters.executors.deerflow.worker import DeerFlowWorker
    from services.control_plane.store import Store

    db = Store()
    before = db.get("attempts", order.attempt_id)
    attempts = len(db.list("attempts"))
    def dispatches():
        return sum(event["event_type"] == "DEERFLOW_DISPATCH_AUTHORIZED"
                   for event in db.events(order.project_id, limit=1000)["items"])
    initial_dispatches = dispatches()
    worker = DeerFlowWorker(kernel, gateway, MODEL)
    recovered, run = worker.recover(order.task_id, {"identity": order.identity.model_dump(mode="json"),
        "capability_id": before["capability_id"], "idempotency_key": claim_key})
    after = db.get("attempts", order.attempt_id)
    immutable = set(type(order).model_fields) - {"grant_refs", "lease_expires_at"}
    require(recovered.model_dump(mode="json", include=immutable) == order.model_dump(mode="json", include=immutable)
            and run["run_id"] == run_id and run["thread_id"] == order.attempt_id
            and run["status"] in ("pending", "running") and len(db.list("attempts")) == attempts
            and dispatches() == initial_dispatches and after["deerflow_run_id"] == run_id
            and after.get("deerflow_event_cursor", 0) >= before.get("deerflow_event_cursor", 0),
            "Worker recovery changed the original contract, Run, dispatch or cursor")
    return worker, recovered, {"run_id": run_id, "attempt_id": order.attempt_id,
        "cursor_before": before.get("deerflow_event_cursor", 0), "cursor_after": after.get("deerflow_event_cursor", 0),
        "new_dispatch_authorizations": dispatches() - initial_dispatches, "attempt_count": attempts}


def exercise(kernel, directory, release, transport, deadline, summary, *, canary=None):
    from adapters.executors.deerflow.container_broker import make_request
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI
    from adapters.executors.deerflow.container_threads import ContainerThreads
    from adapters.executors.deerflow.provider_broker import HostTextBroker
    from adapters.executors.deerflow.worker import DeerFlowWorker
    from packages.contracts.deerflow_context import digest, dispatch_prompt
    from packages.contracts.deerflow_inference import build_inference_request
    from services.control_plane.store import Store

    class ObservedBroker(HostTextBroker):
        response_body = None

        def complete(self, run_id, request_id, prompt_sha256):
            response = super().complete(run_id, request_id, prompt_sha256)
            self.response_body = response
            return response

    order = generation = request = broker = sender = closure = None
    owned = {}
    report = summary["cleanup"]
    phase = "claim-and-prepare"
    try:
        order, context, pinned, grant = _claim(kernel, release, owned)
        attempt_id, instance_id = order.attempt_id, str(uuid4())
        fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        prefix = f"/api/v1/attempts/{attempt_id}/deerflow-container"
        prompt = dispatch_prompt(order.task_input, grant)
        input_hash = digest(prompt)
        approved_body = build_inference_request(prompt)
        prepared = kernel_json(kernel, "POST", f"/api/v2/host/attempts/{attempt_id}/deerflow-dispatch",
                               {**fence, "model_name": MODEL, "phase": "prepare"})
        require(prepared["decision"] == "ALLOW" and prepared["grant_id"] == grant and prepared["input_sha256"] == input_hash,
                "Prepared Broker dispatch differs from its approved input")
        summary.update(attempt_id=attempt_id, instance_id=instance_id, grant_id=grant, input_sha256=input_hash,
                       context_sha256=context["sha256"], execution_manifest_sha256=pinned["sha256"])

        phase = "register-and-arm"
        cli = DockerCLI(directory, timeout=10)
        profile = _image_profile(cli, attempt_id, instance_id, deadline)
        profile_hash = ContainerRuntime._profile_digest(profile)
        template = profile.template_sha256()
        require(template == release["profile_template_sha256"], "Container profile differs from the pinned release")
        identity = {"instance_id": instance_id, "image_id": IMAGE_ID, "profile_sha256": profile_hash}
        registration = {**identity, "execution_manifest_sha256": pinned["sha256"], "context_manifest_sha256": context["sha256"],
                        "profile_template_sha256": template, "limit_ms": int((deadline - monotonic()) * 1000)}
        generation = Generation(ContainerRuntime(profile, directory, cli, deadline=deadline))
        registered = kernel_json(kernel, "POST", prefix, {**fence, **registration})
        require(registered["state"] == "REGISTERED" and registered["grant_id"] == grant
                and all(registered[key] == value for key, value in registration.items()), "Kernel container registration differs")
        utc = datetime.fromisoformat(registered["deadline_at"]).timestamp()
        generation.runtime = ContainerRuntime(profile, directory, cli, deadline=deadline, deadline_utc=utc)
        _create_and_arm(generation, report)
        container_id = generation.container_id
        summary.update(container_id=container_id, profile_sha256=profile_hash, deadline_at=registered["deadline_at"])
        observe = {**fence, **identity, "container_id": container_id}
        kernel_json(kernel, "POST", prefix + "/observe", {**observe, "state": "created"})
        runtime = ContainerRuntime(profile, directory, cli, deadline=generation.runtime.deadline - 40, deadline_utc=utc)
        require(runtime.start() == container_id, "Broker start changed the full container ID")
        runtime.install({"attempt_id": attempt_id, "instance_id": instance_id, "container_id": container_id,
                         "grant_id": grant, "prompt_sha256": input_hash, "files": {}, "mode": "text-broker"})
        health = ContainerRuntime(profile, directory, cli, deadline=min(runtime.deadline, monotonic() + 30), deadline_utc=utc)
        save_json(directory, "readiness.json", ready(health))
        observed = kernel_json(kernel, "POST", prefix + "/observe", {**observe, "state": "running"})
        require(observed["state"] == "RUNNING" and observed["container_id"] == container_id
                and observed["deadline_at"] == registered["deadline_at"], "Wrong running container observation")

        phase = "native-mailbox"
        worker = DeerFlowWorker(kernel, ContainerThreads(runtime), MODEL)
        run_id = worker.start(order)["run_id"]
        summary["run_id"] = run_id
        worker, order, summary["live_run_recovery"] = _recover_live_worker(kernel, ContainerThreads(runtime), order, run_id)
        request = make_request(run_id, input_hash)
        sender = OneTurnSender(transport, approved_body)
        broker = ObservedBroker(kernel, order, runtime, sender)
        delivered = False
        while monotonic() < runtime.deadline:
            if not delivered:
                delivered = broker.pump_once()
            run = worker.poll(order, run_id)
            if run["status"] == "success":
                break
            require(run["status"] in ("pending", "running"), "Text Broker Run did not succeed")
            sleep(min(0.25, max(0, runtime.deadline - monotonic())))
        else:
            raise TimeoutError("Text Broker Run deadline elapsed")
        require(delivered, "Native Run has no acknowledged Host Broker delivery")
        summary["delivery"] = verify_delivery(run, broker.response_body, MARKER)
        summary["turn"] = _verify_turn(order, request, approved_body, sender, summary)

        phase = "kernel-result"
        result = worker.submit_receipt(order, run_id, expected_marker=MARKER)
        summary["artifacts"] = _verify_artifacts(directory, order, run, result, summary)
        save_json(directory, "kernel-result.json", result)
        if canary is not None:
            from scripts.deerflow_l2_canary import observe_container
            require(summary["mode"] == "synthetic" and transport.canary_uses == 1,
                    "Canary observation requires one synthetic credential use")
            native_canary = observe_container(runtime, canary)

        phase = "cleanup-and-replay"
        _cleanup_generation(generation, "success", report)
        _require_watchdog_receipt(generation.receipt, attempt_id=attempt_id, instance_id=instance_id,
                                  container_id=container_id, reason="success")
        require(generation.acknowledged and generation.absent and report.get("watchdog_exit_code") == 0,
                "Expected verified timely watchdog cleanup")
        closure = _kernel_close(kernel, order, fence, (generation,))
        _verify_closure(closure, summary)
        save_json(directory, "kernel-container-closure.json", closure)
        _, closure_digest = _read_evidence(directory / "kernel-container-closure.json")
        _replay_saved_result(worker, order, run_id, result)
        if canary is not None:
            from scripts.deerflow_l2_canary import verify_canary
            summary["secret_canary"] = verify_canary(canary, native_canary, directory,
                build_manifest_sha256=release["build_manifest_sha256"])
            summary["secret_canary"]["synthetic_credential_uses"] = transport.canary_uses
            summary["secret_canary"].update({key: summary[key] for key in
                ("attempt_id", "run_id", "container_id", "release_metadata_sha256")})
            save_json(directory, "secret-canary.json", summary["secret_canary"])
            _, summary["secret_canary_sha256"] = _read_evidence(directory / "secret-canary.json")
            _verified_canary_scope(directory, summary)
        summary.update(status="PASSED", post_removal_replay="IDENTICAL_WITHOUT_GATEWAY",
                       independent_absence="FULL_ID_VERIFIED", kernel_cleanup=closure, kernel_cleanup_sha256=closure_digest)
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__}
    finally:
        summary["sender_calls"] = 0 if sender is None else sender.calls
        summary["external_provider_requests"] = summary["sender_calls"] if summary["mode"] == "live" else 0
        order = order or owned.get("order")
        if order is not None and summary["status"] != "PASSED":
            fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
            try:
                summary["failure_authority_revocation"] = _revoke_probe_authority(
                    kernel, order, claim_key="text-broker-probe-claim")
            except Exception as error:
                summary["authority_revocation_error"] = {"type": type(error).__name__}
            if generation is not None:
                try:
                    _cleanup_generation(generation, "cancel", report)
                    summary["independent_absence"] = report.get("independent_absence", "UNVERIFIED")
                except Exception as error:
                    report["error"] = {"type": type(error).__name__}
                try:
                    if closure is None:
                        closure = _kernel_close(kernel, order, fence, (generation,))
                    if closure is not None:
                        summary["kernel_cleanup"] = closure
                except Exception as error:
                    summary["kernel_cleanup_error"] = {"type": type(error).__name__}
            if broker is not None and request is not None:
                cache = directory / "provider-broker" / f"{request['request_id']}.json"
                if cache.is_file():
                    try:
                        summary["failure_usage_reconciliation"] = broker.reconcile(request["request_id"])
                    except Exception as error:
                        summary["reconciliation_error"] = {"type": type(error).__name__}


def run_probe(name, *, live=False, synthetic_proof=None):
    require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the verified direct Python 3.12.14 base interpreter")
    require(SITE_PACKAGES.is_dir(), "Project site-packages are unavailable")
    site.addsitedir(str(SITE_PACKAGES))
    from packages.contracts.deerflow_inference import inference_policy_sha256

    require(isinstance(name, str) and _NAME.fullmatch(name), "Expected a new evidence directory name")
    require(EVIDENCE.is_dir() and EVIDENCE.resolve() == EVIDENCE, "Evidence root must stay inside the project")
    require((not live and synthetic_proof is None)
            or (live and isinstance(synthetic_proof, str) and _NAME.fullmatch(synthetic_proof) and synthetic_proof != name),
            "Live mode requires an explicit prior synthetic run name")
    release, release_digest = verified_release()
    require(release["egress_policy_sha256"] == inference_policy_sha256(), "Host inference policy differs from the pinned release")
    if live:
        _verified_synthetic_scope(EVIDENCE / synthetic_proof / "summary.json", release_digest)
    directory = EVIDENCE / name
    directory.mkdir(mode=0o700, exist_ok=False)
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_AUTH_REQUIRED="0", CEO_AGENT_SCHEDULER_INTERVAL="300",
                      PYTHON_DOTENV_DISABLED="1")
    summary = {"status": "FAILED", "mode": "live" if live else "synthetic", "image_id": IMAGE_ID,
               "release_metadata_sha256": release_digest, "cleanup": {}, "independent_absence": "UNVERIFIED",
               "sender_calls": 0, "external_provider_requests": 0, "independent_review_performed": False,
               "review_note": "未经人工抽验"}
    try:
        with ledger_scope(directory, live=live), _synthetic_credential(enabled=not live) as (canary, transport):
            if live:
                from adapters.executors.deerflow.provider_http import FixedHTTPSender

                api_key = os.environ.pop("DEEPSEEK_API_KEY", None)
                require(bool(api_key), "Live Provider credential injection is missing")
                transport = FixedHTTPSender(api_key)
                del api_key
                summary["synthetic_proof"] = synthetic_proof
            with kernel_api(directory) as kernel:
                exercise(kernel, directory, release, transport, monotonic() + 180, summary, canary=canary)
    except Exception as error:
        summary["status"] = "FAILED"
        summary.setdefault("error", {"phase": "probe-initialization", "type": type(error).__name__})
    save_json(directory, "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "PASSED" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="new evidence directory name")
    parser.add_argument("--live", action="store_true", help="use one authorized Provider send")
    parser.add_argument("--synthetic-proof", help="name of a passed synthetic run of this release")
    args = parser.parse_args()
    try:
        result = run_probe(args.name, live=args.live, synthetic_proof=args.synthetic_proof)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Text Broker probe failed ({type(error).__name__})", file=sys.stderr)
        result = 1
    raise SystemExit(result)
