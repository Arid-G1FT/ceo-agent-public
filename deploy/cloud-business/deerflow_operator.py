"""Read-only request authorization for a scope created by a trusted cloud operator."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from threading import Lock
from time import monotonic
from types import MappingProxyType

from packages.contracts.deerflow import current_deerflow_run
from services.control_plane.deerflow_container_lifecycle import _grant_ids
from services.control_plane.host import fingerprint


MAX_BODY_BYTES = 1 << 20
_MAX_REQUESTS = 512
_MAX_SCOPE_SECONDS = 900
_TARGET = re.compile(r"/[a-z0-9/-]{1,191}")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_IDENTITY_FIELDS = {"agent_id", "provider_session_id", "harness"}
_OWNER_FIELDS = {"identity", "lease_id", "fencing_token"}
_HOST = "/api/v2/host"
_CONTAINER = "/deerflow-container"
_RESUME_BINDING = "/deerflow-resume-binding"
_HOST_ACTIONS = {
    "/heartbeat", "/deerflow-dispatch", "/deerflow-run", "/deerflow-events", "/deerflow-outputs",
    "/deerflow-resume", _RESUME_BINDING, "/deerflow-stop-observation", "/cancel",
}
_CONTAINER_ACTIONS = {_CONTAINER + suffix for suffix in (
    "", "/observe", "/inference-authorize", "/checkpoint", "/checkpoint-seal", "/replace",
    "/cleanup", "/result", "/abandon",
)}
_CANCELLED_OBSERVATIONS = {
    "/cancel", "/deerflow-run", "/deerflow-events", "/deerflow-stop-observation", _RESUME_BINDING,
    _CONTAINER + "/cleanup", _CONTAINER + "/abandon", _CONTAINER + "/result",
}
_NATIVE_OUTCOMES = {"success": ("SUBMITTED", "success"), "error": ("FAILED", "error"),
                    "timeout": ("FAILED", "upstream_timeout"), "interrupted": ("FAILED", "interrupted")}
_ATTEMPT_READ = re.compile(r"/api/v1/attempts/(?P<id>[^/]+)")
_HOST_ATTEMPT = re.compile(_HOST + r"/attempts/(?P<id>[^/]+)(?P<action>/.*)")
_NATIVE_ATTEMPT = re.compile(r"/api/v1/attempts/(?P<id>[^/]+)(?P<action>/.*)")
_ARTIFACT_READ = re.compile(r"/api/v1/artifacts/(?P<id>[^/]+)(?:/download)?")


class OperatorRequestDenied(PermissionError):
    """The request may not be forwarded to the Kernel."""


def _allow(condition):
    if not condition:
        raise OperatorRequestDenied("Request is outside the active DeerFlow operator scope")


def _uuid(value):
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def _sha256(value):
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _label(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 192


@dataclass(frozen=True)
class OperatorScope:
    """An internal authority snapshot. The caller must authenticate the operator first."""

    project_id: str
    task_id: str
    identity: Mapping
    role: str
    expires_at: datetime
    max_requests: int
    claim_key: str | None = None
    attempt_id: str | None = None

    def __post_init__(self):
        valid_role = ((self.role == "worker" and _label(self.claim_key) and self.attempt_id is None)
                      or (self.role == "reviewer" and self.claim_key is None and _uuid(self.attempt_id)))
        if (not valid_role or not _uuid(self.project_id) or not _uuid(self.task_id)
                or not isinstance(self.expires_at, datetime) or self.expires_at.utcoffset() is None
                or type(self.max_requests) is not int or not 1 <= self.max_requests <= _MAX_REQUESTS
                or not isinstance(self.identity, Mapping) or set(self.identity) != _IDENTITY_FIELDS
                or not all(_label(value) for value in self.identity.values())):
            raise ValueError("Invalid DeerFlow operator scope")
        object.__setattr__(self, "identity", MappingProxyType(dict(self.identity)))


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def _parse_body(method, body):
    if method == "GET":
        _allow(body is None)
        return None
    _allow(type(body) is bytes and 0 < len(body) <= MAX_BODY_BYTES)
    try:
        parsed = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=_finite_number, parse_float=_finite_number)
    except (ValueError, RecursionError):
        raise OperatorRequestDenied("Invalid DeerFlow operator request body") from None
    _allow(isinstance(parsed, dict))
    return parsed


def _bound_resume(attempt, body):
    _allow(set(body) == _OWNER_FIELDS | {"run_id", "child_run_id", "key", "instance_id", "container_id"})
    parent, child, key = body["run_id"], body["child_run_id"], body["key"]
    _allow(all(_uuid(value) for value in (parent, child, key, body["instance_id"])) and _sha256(body["container_id"]))
    container = attempt.get("deerflow_container")
    _allow(isinstance(container, dict) and (container.get("state"), container.get("instance_id"), container.get("container_id"))
           == ("RUNNING", body["instance_id"], body["container_id"]))
    active = current_deerflow_run(attempt)
    lineage = attempt.get("deerflow_continuations", [])
    _allow(isinstance(lineage, list) and all(isinstance(step, dict) for step in lineage))
    if lineage and active == child:
        latest = lineage[-1]
        _allow((latest.get("run_id"), latest.get("parent_run_id"), latest.get("key")) == (child, parent, key))
        return
    pending = attempt.get("deerflow_resume_pending")
    _allow(isinstance(pending, dict) and active == parent
           and (pending.get("parent_run_id"), pending.get("key")) == (parent, key)
           and child not in (parent, attempt.get("deerflow_run_id"))
           and all(step.get("run_id") != child for step in lineage))


def _native_terminal(attempt):
    container = attempt.get("deerflow_container")
    run = current_deerflow_run(attempt)
    native = attempt.get("deerflow_gateway_status")
    _allow(isinstance(container, dict) and container.get("scope") == "dedicated_linux_gateway_container"
           and container.get("state") in ("RUNNING", "CLOSED")
           and _uuid(container.get("instance_id")) and _sha256(container.get("container_id"))
           and _uuid(run) and isinstance(native, str) and native in _NATIVE_OUTCOMES
           and attempt.get("deerflow_terminal_event_seen") is True and not attempt.get("deerflow_resume_pending"))
    status, reason = _NATIVE_OUTCOMES[native]
    return container, run, status, reason


def _closed_receipt(attempt, container, run, status, reason):
    receipt = container.get("lifecycle_receipt")
    _allow(container.get("state") == "CLOSED" and attempt.get("execution_lease_closed") is True
           and "lease_expires_at" in attempt and attempt["lease_expires_at"] is None
           and attempt.get("status") == status and attempt.get("trace_id") == run
           and isinstance(receipt, dict) and receipt.get("process_cleanup_status") == "CLEANED"
           and receipt.get("container_absent") is True and receipt.get("kernel_lease") == "CLOSED"
           and receipt.get("ephemeral") == "CONTAINER_REMOVED" and _sha256(receipt.get("proof_sha256"))
           and (receipt.get("attempt_id"), receipt.get("instance_id"), receipt.get("container_id"),
                receipt.get("run_id"), receipt.get("reason"))
           == (attempt["attempt_id"], container["instance_id"], container["container_id"], run, reason))
    return receipt


class OperatorRequestGate:
    """One bounded gate per authenticated session. Forward only the returned parsed body."""

    def __init__(self, scope, store):
        _allow(isinstance(scope, OperatorScope))
        self._scope = scope
        self._store = store
        self._remaining = scope.max_requests
        remaining_seconds = (scope.expires_at - datetime.now(timezone.utc)).total_seconds()
        self._deadline = monotonic() + min(_MAX_SCOPE_SECONDS, remaining_seconds)
        self._lock = Lock()
        self._capability_id = fingerprint(dict(scope.identity))

    def _check_time(self):
        _allow(monotonic() < self._deadline and datetime.now(timezone.utc) < self._scope.expires_at)

    def remaining_seconds(self):
        return max(0, min(self._deadline - monotonic(),
                          (self._scope.expires_at - datetime.now(timezone.utc)).total_seconds()))

    def authorize_request(self, method, path, body=None):
        with self._lock:
            self._check_time()
            _allow(self._remaining > 0)
            self._remaining -= 1
        _allow(method in ("GET", "POST") and isinstance(path, str) and _TARGET.fullmatch(path) is not None)
        payload = _parse_body(method, body)
        if self._scope.role == "worker":
            self._authorize_worker(method, path, payload)
        else:
            self._authorize_reviewer(method, path, payload)
        self._check_time()
        return payload

    def _get(self, table, identifier):
        try:
            record = self._store.get(table, identifier)
        except KeyError:
            raise OperatorRequestDenied("Requested object is outside the DeerFlow operator scope") from None
        _allow(isinstance(record, dict))
        return record

    def _task(self):
        task = self._get("tasks", self._scope.task_id)
        _allow((task.get("task_id"), task.get("project_id")) == (self._scope.task_id, self._scope.project_id))
        return task

    def _attempt(self, attempt_id):
        _allow(_uuid(attempt_id))
        task = self._task()
        _allow(isinstance(task.get("attempt_ids"), list) and attempt_id in task["attempt_ids"])
        attempt = self._get("attempts", attempt_id)
        _allow((attempt.get("attempt_id"), attempt.get("task_id"), attempt.get("provider"))
               == (attempt_id, self._scope.task_id, "host"))
        return attempt

    def _worker_attempt(self, attempt_id):
        attempt = self._attempt(attempt_id)
        record = self._get("host_work_orders", attempt_id)
        order = record.get("order")
        _allow(attempt.get("host_identity") == self._scope.identity and attempt.get("capability_id") == self._capability_id
               and record.get("claim_key") == self._scope.claim_key and record.get("attempt_id") == attempt_id
               and isinstance(order, dict) and order.get("identity") == self._scope.identity
               and (order.get("attempt_id"), order.get("project_id"), order.get("task_id"))
               == (attempt_id, self._scope.project_id, self._scope.task_id))
        return attempt, order

    def _authorize_worker(self, method, path, body):
        task_id = self._scope.task_id
        if method == "GET":
            if path == "/api/v1/system/status":
                # This route provides readiness and backend diagnostics only.
                return
            if path == f"/api/v1/tasks/{task_id}":
                self._task()
                return
            match = _ATTEMPT_READ.fullmatch(path)
            _allow(match is not None)
            self._worker_attempt(match["id"])
            return

        _allow(body.get("identity") == self._scope.identity)
        if path in (f"{_HOST}/tasks/{task_id}/claim", f"{_HOST}/tasks/{task_id}/deerflow-recovery"):
            _allow(body.get("capability_id") == self._capability_id and body.get("idempotency_key") == self._scope.claim_key)
            self._task()
            return
        if path == _HOST + "/results":
            attempt_id, action = body.get("attempt_id"), "/results"
        else:
            match = _HOST_ATTEMPT.fullmatch(path)
            if match is not None:
                _allow(match["action"] in _HOST_ACTIONS)
            else:
                match = _NATIVE_ATTEMPT.fullmatch(path)
                _allow(match is not None and match["action"] in _CONTAINER_ACTIONS)
            attempt_id, action = match["id"], match["action"]

        attempt, order = self._worker_attempt(attempt_id)
        source = attempt
        if attempt.get("status") == "CANCELLED":
            _allow(action in _CANCELLED_OBSERVATIONS)
            source = order
        _allow(all(_label(body.get(key)) and body[key] == source.get(key) for key in ("lease_id", "fencing_token")))
        if action == "/cancel":
            run_id = body.get("run_id")
            _allow(set(body) == _OWNER_FIELDS | {"run_id"} and _uuid(run_id) and run_id == current_deerflow_run(attempt))
        elif action == _RESUME_BINDING:
            _allow(all(body[key] == order.get(key) for key in ("lease_id", "fencing_token")))
            _bound_resume(attempt, body)
        elif action == "/results":
            container, run, status, reason = _native_terminal(attempt)
            _allow(attempt.get("status") in ("RUNNING", status)
                   and (body.get("trace_id"), body.get("status"), body.get("idempotency_key"))
                   == (run, status, "deerflow-run-" + run))
            if container["state"] == "CLOSED":
                # The Kernel still checks the saved result fingerprint before returning its receipt.
                _closed_receipt(attempt, container, run, status, reason)
        elif action == _CONTAINER + "/result":
            container, run, status, reason = _native_terminal(attempt)
            _closed_receipt(attempt, container, run, status, reason)
            _allow((body.get("run_id"), body.get("instance_id"), body.get("container_id"))
                   == (run, container["instance_id"], container["container_id"]))

    def _authorize_accepted_review(self, attempt):
        container, run, status, reason = _native_terminal(attempt)
        _allow(status == "SUBMITTED")
        receipt = _closed_receipt(attempt, container, run, status, reason)
        _allow(_uuid(attempt.get("deerflow_grant_id")))
        grants = _grant_ids(attempt)
        _allow(receipt.get("grant_status") == dict.fromkeys(grants, "REVOKED"))
        for grant_id in grants:
            _allow(_uuid(grant_id))
            grant = self._get("policy_grants", grant_id)
            _allow((grant.get("grant_id"), grant.get("project_id"), grant.get("resource_root"), grant.get("status"))
                   == (grant_id, self._scope.project_id, "deerflow/" + self._scope.task_id, "REVOKED"))

    def _authorize_reviewer(self, method, path, body):
        attempt_id = self._scope.attempt_id
        review = method == "POST" and path == f"{_HOST}/attempts/{attempt_id}/review"
        artifact = _ARTIFACT_READ.fullmatch(path) if method == "GET" else None
        _allow(review or artifact is not None or (method == "GET" and path in (
            f"/api/v1/attempts/{attempt_id}", f"/api/v1/tasks/{self._scope.task_id}",
        )))
        attempt = self._attempt(attempt_id)
        owner = attempt.get("host_identity")
        _allow(attempt.get("status") == "SUBMITTED" and isinstance(owner, dict) and set(owner) == _IDENTITY_FIELDS
               and all(_label(owner[key]) for key in _IDENTITY_FIELDS)
               and all(owner[key] != self._scope.identity[key] for key in ("provider_session_id", "agent_id")))
        if artifact is not None:
            artifact_id = artifact["id"]
            artifact_ids = attempt.get("artifact_ids")
            _allow(_uuid(artifact_id) and isinstance(artifact_ids, list) and artifact_id in artifact_ids)
            record = self._get("artifacts", artifact_id)
            _allow((record.get("artifact_id"), record.get("attempt_id"), record.get("project_id"), record.get("host_identity"))
                   == (artifact_id, attempt_id, self._scope.project_id, owner))
        if review:
            refs, owned_refs = body.get("evidence_refs"), attempt.get("evidence_ids")
            _allow(body.get("identity") == self._scope.identity and isinstance(refs, list) and refs
                   and all(_uuid(ref) for ref in refs)
                   and isinstance(owned_refs, list) and all(_uuid(ref) for ref in owned_refs)
                   and len(refs) == len(set(refs)) and set(refs) == set(owned_refs))
            if body.get("conclusion") == "PASSED":
                self._authorize_accepted_review(attempt)
