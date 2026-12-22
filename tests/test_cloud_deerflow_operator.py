from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys

import pytest


MODULE = Path(__file__).resolve().parents[1] / "deploy/cloud-business/deerflow_operator.py"
PROJECT, OTHER_PROJECT, TASK, OTHER_TASK, ATTEMPT, FOREIGN_ATTEMPT, OTHER_CLAIM, ARTIFACT, FOREIGN_ARTIFACT, EVIDENCE, RUN = (
    f"00000000-0000-4000-8000-{value:012x}" for value in range(1, 12)
)
WORKER = {"harness": "workflow_worker", "provider_session_id": "runner-session", "agent_id": "windows-l2"}
REVIEWER = {"harness": "workflow_worker", "provider_session_id": "review-session", "agent_id": "independent-reviewer"}
KEY = "operator-assigned-claim"
LEASE = "lease-42"
FENCE = "fence-7"
HOST = "/api/v2/host"
CLAIM = f"{HOST}/tasks/{TASK}/claim"
TASK_PATH = f"/api/v1/tasks/{TASK}"
ATTEMPT_PATH = f"/api/v1/attempts/{ATTEMPT}"
HOST_ATTEMPT = f"{HOST}/attempts/{ATTEMPT}"
CONTAINER = ATTEMPT_PATH + "/deerflow-container"
REVIEW = HOST_ATTEMPT + "/review"
RESUME = HOST_ATTEMPT + "/deerflow-resume"
RESUME_BINDING = RESUME + "-binding"
CHECKPOINT, RESUME_KEY, CONTAINER_INSTANCE, CHILD_RUN, DISPATCH_GRANT, RESUME_GRANT = (
    f"00000000-0000-4000-8000-{value:012x}" for value in range(12, 18)
)


@pytest.fixture(scope="module")
def operator():
    spec = spec_from_file_location("cloud_deerflow_operator", MODULE)
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules[spec.name]


def capability(identity):
    return sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def claim_body():
    return {"identity": dict(WORKER), "capability_id": capability(WORKER), "idempotency_key": KEY}


def owned_body(**extra):
    return {"identity": dict(WORKER), "lease_id": LEASE, "fencing_token": FENCE, **extra}


class ReadOnlyStore:
    def __init__(self):
        self.rows = {
            "tasks": {
                TASK: {"task_id": TASK, "project_id": PROJECT, "attempt_ids": [ATTEMPT, OTHER_CLAIM]},
                OTHER_TASK: {"task_id": OTHER_TASK, "project_id": OTHER_PROJECT, "attempt_ids": [FOREIGN_ATTEMPT]},
            },
            "attempts": {key: {"attempt_id": key, "task_id": task, "provider": "host", "status": "RUNNING",
                                "host_identity": dict(WORKER), "lease_id": LEASE, "fencing_token": FENCE,
                                "capability_id": capability(WORKER), "deerflow_run_id": RUN,
                                "artifact_ids": [artifact] if artifact else [], "evidence_ids": [EVIDENCE]}
                         for key, task, artifact in ((ATTEMPT, TASK, ARTIFACT), (OTHER_CLAIM, TASK, None),
                                                     (FOREIGN_ATTEMPT, OTHER_TASK, FOREIGN_ARTIFACT))},
            "host_work_orders": {
                key: {"attempt_id": key, "claim_key": KEY if key != OTHER_CLAIM else "different-claim",
                      "order": {"attempt_id": key, "project_id": project, "task_id": task, "identity": dict(WORKER),
                                "lease_id": LEASE, "fencing_token": FENCE}}
                for key, project, task in ((ATTEMPT, PROJECT, TASK), (OTHER_CLAIM, PROJECT, TASK),
                                           (FOREIGN_ATTEMPT, OTHER_PROJECT, OTHER_TASK))
            },
            "artifacts": {
                ARTIFACT: {"artifact_id": ARTIFACT, "attempt_id": ATTEMPT, "project_id": PROJECT,
                           "host_identity": dict(WORKER)},
                FOREIGN_ARTIFACT: {"artifact_id": FOREIGN_ARTIFACT, "attempt_id": FOREIGN_ATTEMPT,
                                   "project_id": OTHER_PROJECT, "host_identity": dict(WORKER)},
            },
        }
        self.reads = []

    def get(self, table, identifier):
        self.reads.append((table, identifier))
        return self.rows[table][identifier]


def scope_for(operator, role="worker", **extra):
    worker = role == "worker"
    fields = {"project_id": PROJECT, "task_id": TASK, "identity": dict(WORKER if worker else REVIEWER), "role": role,
              "expires_at": datetime.now(timezone.utc) + timedelta(minutes=3), "max_requests": 32,
              "claim_key": KEY if worker else None, "attempt_id": None if worker else ATTEMPT}
    return operator.OperatorScope(**(fields | extra))


@pytest.fixture
def store():
    return ReadOnlyStore()


def check(gate, method, path, body=None):
    encoded = json.dumps(body).encode() if body is not None else None
    return gate.authorize_request(method, path, encoded)


def test_scope_copies_identity_and_cannot_be_reassigned(operator):
    identity = dict(WORKER)
    scope = scope_for(operator, identity=identity)
    identity["agent_id"] = REVIEWER["agent_id"]
    assert dict(scope.identity) == WORKER
    with pytest.raises(FrozenInstanceError):
        scope.task_id = OTHER_TASK
    with pytest.raises(TypeError):
        scope.identity["agent_id"] = REVIEWER["agent_id"]


def test_worker_can_claim_its_task_before_an_attempt_exists(operator, store):
    store.rows["tasks"][TASK]["attempt_ids"] = []
    store.rows["attempts"].clear()
    store.rows["host_work_orders"].clear()
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    assert check(gate, "POST", CLAIM, claim_body()) == claim_body()


# The request gate checks scope. The actual Kernel owns each route's complete request schema.
@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/api/v1/system/status", None),
    ("GET", TASK_PATH, None),
    ("GET", ATTEMPT_PATH, None),
    ("POST", f"{HOST}/tasks/{TASK}/deerflow-recovery", {**claim_body(), "model_name": "offline-regional-sales"}),
    ("POST", HOST_ATTEMPT + "/heartbeat", owned_body(source_ref="deerflow:pre-dispatch")),
    ("POST", HOST_ATTEMPT + "/deerflow-dispatch", owned_body(model_name="offline-regional-sales")),
    ("POST", HOST_ATTEMPT + "/deerflow-run", owned_body(run_id=RUN)),
    ("POST", HOST_ATTEMPT + "/deerflow-events", owned_body(run_id=RUN, events=[])),
    ("POST", HOST_ATTEMPT + "/cancel", owned_body(run_id=RUN)),
    ("POST", CONTAINER, owned_body(instance_id=OTHER_CLAIM, limit_ms=180000)),
    ("POST", CONTAINER + "/observe", owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64)),
    ("POST", CONTAINER + "/inference-authorize", owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64)),
    ("POST", CONTAINER + "/checkpoint", owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64)),
    ("POST", CONTAINER + "/checkpoint-seal", owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64)),
    ("POST", CONTAINER + "/replace", owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64)),
    ("POST", CONTAINER + "/cleanup", owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64)),
    ("POST", CONTAINER + "/abandon", owned_body(instance_id=OTHER_CLAIM)),
])
def test_worker_allowlist_admits_only_the_scoped_existing_route(operator, store, method, path, body):
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    assert check(gate, method, path, body) == body


@pytest.mark.parametrize(("path", "body"), [
    ("/api/v1/projects", {"title": "unapproved project"}),
    (f"/api/v1/projects/{PROJECT}/plan", {"tasks": []}),
    ("/api/v1/decisions", {}),
    (f"/api/v1/decisions/{EVIDENCE}/approve", {}),
    ("/api/v1/permissions/grants", {}),
    (HOST + "/capabilities", {"identity": WORKER}),
    (REVIEW, {"identity": WORKER}),
    (CONTAINER + "/invented", owned_body()),
    (HOST_ATTEMPT + "/cancel", owned_body()),
])
def test_worker_cannot_create_approve_delegate_or_use_unchecked_cancel(operator, store, path, body):
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", path, body)


@pytest.mark.parametrize("change", ["identity", "capability_id", "idempotency_key"])
def test_claim_and_recovery_reject_rebinding_identity_capability_or_claim(operator, store, change):
    body = claim_body()
    body[change] = dict(REVIEWER) if change == "identity" else "caller-selected"
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", CLAIM, body)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", f"{HOST}/tasks/{TASK}/deerflow-recovery", {**body, "model_name": "offline-regional-sales"})


@pytest.mark.parametrize(("method", "path", "body"), [
    ("POST", f"{HOST}/tasks/{OTHER_TASK}/claim", claim_body()),
    ("GET", f"/api/v1/tasks/{OTHER_TASK}", None),
    ("GET", f"/api/v1/attempts/{FOREIGN_ATTEMPT}", None),
    ("GET", f"/api/v1/attempts/{OTHER_CLAIM}", None),
    ("POST", f"/api/v1/attempts/{FOREIGN_ATTEMPT}/deerflow-container/cleanup", owned_body()),
    ("POST", HOST + "/results", owned_body(attempt_id=FOREIGN_ATTEMPT, trace_id=RUN)),
    ("POST", HOST + "/results", owned_body(attempt_id=OTHER_CLAIM, trace_id=RUN)),
    ("POST", HOST_ATTEMPT + "/heartbeat", owned_body(identity=REVIEWER)),
    ("POST", HOST_ATTEMPT + "/heartbeat", owned_body(fencing_token="old-fence")),
    ("POST", CONTAINER + "/cleanup", owned_body(lease_id="unowned-lease")),
])
def test_worker_cannot_move_its_scope_to_a_different_task_attempt_or_owner(operator, store, method, path, body):
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, method, path, body)


def test_cancelled_attempt_cleanup_uses_the_original_work_order_fence(operator, store):
    store.rows["attempts"][ATTEMPT].update(status="CANCELLED", lease_id=None, fencing_token="cancelled-fence")
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    body = owned_body(instance_id=OTHER_CLAIM, container_id="a" * 64, container_absent=True)
    assert check(gate, "POST", CONTAINER + "/cleanup", body) == body
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", HOST_ATTEMPT + "/heartbeat", owned_body(source_ref="after-cancel"))


def test_cancel_requires_the_current_checkpoint_run_and_exact_owner_fields(operator, store):
    child_run = "10000000-0000-4000-8000-000000000001"
    store.rows["attempts"][ATTEMPT]["deerflow_current_run_id"] = child_run
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    assert check(gate, "POST", HOST_ATTEMPT + "/cancel", owned_body(run_id=child_run)) == owned_body(run_id=child_run)
    for body in (owned_body(run_id=RUN), owned_body(run_id=child_run, reason="unbound-admin-reason")):
        with pytest.raises(operator.OperatorRequestDenied):
            check(gate, "POST", HOST_ATTEMPT + "/cancel", body)


@pytest.fixture
def cancelled_continuation(store):
    attempt = store.rows["attempts"][ATTEMPT]
    attempt.update(status="CANCELLED", lease_id=None, fencing_token="cancelled-fence", deerflow_continuations=[],
                   deerflow_container={"state": "RUNNING", "instance_id": CONTAINER_INSTANCE, "container_id": "a" * 64},
                   deerflow_resume_pending={"key": RESUME_KEY, "parent_run_id": RUN, "checkpoint_id": CHECKPOINT,
                                            "interrupt_id": "1" * 32, "reply_sha256": "2" * 64,
                                            "model_name": "offline-checkpoint-sales", "grant_id": OTHER_CLAIM})
    body = owned_body(run_id=RUN, child_run_id=CHILD_RUN, key=RESUME_KEY, instance_id=CONTAINER_INSTANCE,
                      container_id="a" * 64)
    return attempt, body


def test_cancelled_reserved_continuation_can_bind_observed_child_with_original_fence(operator, store, cancelled_continuation):
    attempt, body = cancelled_continuation
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    assert check(gate, "POST", RESUME_BINDING, body) == body
    assert attempt["deerflow_resume_pending"]["key"] == RESUME_KEY
    assert "deerflow_current_run_id" not in attempt


def test_cancelled_continuation_replays_only_the_latest_exact_lineage(operator, store, cancelled_continuation):
    attempt, body = cancelled_continuation
    existing = {**attempt["deerflow_resume_pending"], "run_id": CHILD_RUN, "parent_event_cursor": 4}
    attempt.update(deerflow_resume_pending=None, deerflow_current_run_id=CHILD_RUN,
                   deerflow_continuations=[existing])
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    assert check(gate, "POST", RESUME_BINDING, body) == body
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", RESUME_BINDING, {**body, "child_run_id": OTHER_CLAIM})


@pytest.mark.parametrize(("field", "value"), [
    ("run_id", OTHER_CLAIM), ("key", CHECKPOINT), ("child_run_id", RUN),
    ("instance_id", OTHER_CLAIM), ("container_id", "b" * 64),
    ("identity", REVIEWER), ("fencing_token", "cancelled-fence"),
])
def test_cancelled_resume_binding_cannot_change_reservation_or_real_owner(operator, store, cancelled_continuation, field, value):
    _, body = cancelled_continuation
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", RESUME_BINDING, {**body, field: value})


@pytest.mark.parametrize("defect", ["unreserved", "closed-container", "used-child"])
def test_cancelled_resume_binding_requires_pending_or_current_exact_lineage(operator, store, cancelled_continuation, defect):
    attempt, body = cancelled_continuation
    if defect == "unreserved":
        attempt["deerflow_resume_pending"] = None
    elif defect == "closed-container":
        attempt["deerflow_container"]["state"] = "CLOSED"
    else:
        attempt["deerflow_continuations"] = [{"parent_run_id": OTHER_CLAIM, "run_id": CHILD_RUN, "key": CHECKPOINT}]
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", RESUME_BINDING, body)


def test_cancelled_resume_binding_never_reopens_reserve_dispatch_or_output(operator, store, cancelled_continuation):
    _, body = cancelled_continuation
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    requests = (
        (RESUME, owned_body(run_id=RUN, phase="reserve", checkpoint_id=CHECKPOINT,
                            interrupt_id="1" * 32, reply_sha256="2" * 64, model_name="offline-checkpoint-sales",
                            instance_id=body["instance_id"], container_id=body["container_id"])),
        (HOST_ATTEMPT + "/deerflow-dispatch", owned_body(model_name="offline-checkpoint-sales", phase="execute")),
        (HOST_ATTEMPT + "/deerflow-outputs", owned_body(run_id=RUN)),
        (HOST + "/results", owned_body(attempt_id=ATTEMPT, trace_id=CHILD_RUN)),
    )
    for path, request in requests:
        with pytest.raises(operator.OperatorRequestDenied):
            check(gate, "POST", path, request)


@pytest.fixture
def terminal_attempt(store):
    attempt = store.rows["attempts"][ATTEMPT]
    attempt.update(deerflow_container={"scope": "dedicated_linux_gateway_container", "state": "RUNNING",
                                      "instance_id": CONTAINER_INSTANCE, "container_id": "a" * 64},
                   deerflow_current_run_id=CHILD_RUN, deerflow_gateway_status="success", deerflow_terminal_event_seen=True,
                   deerflow_grant_id=DISPATCH_GRANT, deerflow_continuations=[{"grant_id": RESUME_GRANT, "run_id": CHILD_RUN,
                                                                          "parent_run_id": RUN, "key": RESUME_KEY}])
    return attempt


@pytest.fixture
def closed_attempt(store, terminal_attempt):
    terminal_attempt.update(status="SUBMITTED", trace_id=CHILD_RUN, execution_lease_closed=True, lease_expires_at=None)
    container = terminal_attempt["deerflow_container"]
    container.update(state="CLOSED", lifecycle_receipt={
        "attempt_id": ATTEMPT, "instance_id": CONTAINER_INSTANCE, "container_id": "a" * 64, "run_id": CHILD_RUN,
        "reason": "success", "process_cleanup_status": "CLEANED", "container_absent": True, "kernel_lease": "CLOSED",
        "native_lease": "UNAVAILABLE", "grant_status": {DISPATCH_GRANT: "REVOKED", RESUME_GRANT: "REVOKED"},
        "ephemeral": "CONTAINER_REMOVED", "proof_sha256": "b" * 64, "assurance": "host_reported_container_observation",
        "review_note": "未经人工抽验",
    })
    store.rows["policy_grants"] = {
        grant: {"grant_id": grant, "project_id": PROJECT, "resource_root": "deerflow/" + TASK, "status": "REVOKED"}
        for grant in (DISPATCH_GRANT, RESUME_GRANT)
    }
    return terminal_attempt


def result_body(**extra):
    return owned_body(**({"attempt_id": ATTEMPT, "trace_id": CHILD_RUN,
                         "idempotency_key": "deerflow-run-" + CHILD_RUN, "status": "SUBMITTED"} | extra))


@pytest.mark.parametrize(("native_status", "result_status"), [("success", "SUBMITTED"), ("error", "FAILED")])
def test_worker_terminal_result_requires_the_canonical_native_shape(operator, store, terminal_attempt, native_status, result_status):
    terminal_attempt["deerflow_gateway_status"] = native_status
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    body = result_body(status=result_status)
    assert check(gate, "POST", HOST + "/results", body) == body


@pytest.mark.parametrize("defect", ["no-container", "wrong-scope", "registered-only", "partial-container-id", "no-run",
                                    "wrong-run", "nonterminal", "no-terminal-event", "wrong-status", "wrong-key",
                                    "unbound-resume", "plain-failure-without-native"])
def test_worker_cannot_submit_without_a_bound_and_observed_native_terminal_run(operator, store, terminal_attempt, defect):
    attempt, body = terminal_attempt, result_body()
    if defect in {"no-container", "plain-failure-without-native"}:
        attempt.pop("deerflow_container")
        attempt.pop("deerflow_continuations")
        if defect == "plain-failure-without-native":
            body["status"] = "FAILED"
    elif defect == "wrong-scope":
        attempt["deerflow_container"]["scope"] = "unrecognized"
    elif defect == "registered-only":
        attempt["deerflow_container"]["state"] = "REGISTERED"
    elif defect == "partial-container-id":
        attempt["deerflow_container"]["container_id"] = "a" * 12
    elif defect == "no-run":
        attempt.update(deerflow_run_id=None, deerflow_current_run_id=None)
    elif defect == "wrong-run":
        body.update(trace_id=RUN, idempotency_key="deerflow-run-" + RUN)
    elif defect == "nonterminal":
        attempt["deerflow_gateway_status"] = "running"
    elif defect == "no-terminal-event":
        attempt["deerflow_terminal_event_seen"] = False
    elif defect == "wrong-status":
        body["status"] = "FAILED"
    elif defect == "wrong-key":
        body["idempotency_key"] = "deerflow-run-new-key"
    else:
        attempt["deerflow_resume_pending"] = {"parent_run_id": CHILD_RUN, "key": CHECKPOINT}
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", HOST + "/results", body)


def test_closed_container_worker_can_replay_the_same_native_receipt(operator, store, closed_attempt):
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    body = owned_body(run_id=CHILD_RUN, instance_id=CONTAINER_INSTANCE, container_id="a" * 64, marker_sha256=None)
    assert check(gate, "POST", CONTAINER + "/result", body) == body


def review_body(**extra):
    return {"identity": REVIEWER, "evidence_refs": [EVIDENCE], "trace_id": CHILD_RUN, "conclusion": "PASSED"} | extra


@pytest.mark.parametrize("path", [TASK_PATH, ATTEMPT_PATH, f"/api/v1/artifacts/{ARTIFACT}",
                                  f"/api/v1/artifacts/{ARTIFACT}/download"])
def test_reviewer_cannot_read_pending_execution_even_with_an_owned_artifact(operator, store, path):
    gate = operator.OperatorRequestGate(scope_for(operator, "reviewer"), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "GET", path)


@pytest.mark.parametrize("defect", ["other-attempt", "same-session", "same-agent"])
def test_even_reviewer_task_read_requires_its_bound_attempt_and_independent_identity(operator, store, defect):
    attempt = store.rows["attempts"][ATTEMPT]
    attempt["status"] = "SUBMITTED"
    options = {}
    if defect == "other-attempt":
        options["attempt_id"] = FOREIGN_ATTEMPT
    else:
        key = "provider_session_id" if defect == "same-session" else "agent_id"
        options["identity"] = {**REVIEWER, key: WORKER[key]}
    gate = operator.OperatorRequestGate(scope_for(operator, "reviewer", **options), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "GET", TASK_PATH)


def test_reviewer_can_still_read_after_real_host_review_updates_task_done(operator, store, closed_attempt):
    store.rows["tasks"][TASK]["status"] = "DONE"
    closed_attempt["review_id"] = OTHER_CLAIM
    assert closed_attempt["status"] == "SUBMITTED"
    gate = operator.OperatorRequestGate(scope_for(operator, "reviewer"), store)
    assert check(gate, "GET", TASK_PATH) is None
    assert check(gate, "GET", ATTEMPT_PATH) is None
    assert check(gate, "GET", f"/api/v1/artifacts/{ARTIFACT}/download") is None


@pytest.mark.parametrize("defect", ["running-container", "open-lease", "outstanding-lease-expiry", "open-receipt-lease", "no-receipt",
                                    "wrong-attempt", "wrong-run", "wrong-container", "wrong-instance", "cleanup-unknown",
                                    "not-absent", "not-successful", "retained-grant", "missing-resume-grant", "active-grant"])
def test_passed_review_requires_current_run_cleanup_and_all_owned_grants_revoked(operator, store, closed_attempt, defect):
    attempt = closed_attempt
    container = attempt["deerflow_container"]
    receipt = container["lifecycle_receipt"]
    if defect == "running-container":
        container["state"] = "RUNNING"
    elif defect == "open-lease":
        attempt["execution_lease_closed"] = False
    elif defect == "outstanding-lease-expiry":
        attempt["lease_expires_at"] = "2026-11-25T00:00:00Z"
    elif defect == "open-receipt-lease":
        receipt["kernel_lease"] = "OPEN"
    elif defect == "no-receipt":
        container.pop("lifecycle_receipt")
    elif defect in {"wrong-attempt", "wrong-run", "wrong-container", "wrong-instance"}:
        field, value = {"wrong-attempt": ("attempt_id", OTHER_CLAIM), "wrong-run": ("run_id", RUN),
                        "wrong-container": ("container_id", "c" * 64), "wrong-instance": ("instance_id", OTHER_CLAIM)}[defect]
        receipt[field] = value
    elif defect == "cleanup-unknown":
        receipt["process_cleanup_status"] = "UNAVAILABLE"
    elif defect == "not-absent":
        receipt["container_absent"] = False
    elif defect == "not-successful":
        receipt["reason"] = "interrupted"
    elif defect == "retained-grant":
        receipt["grant_status"][DISPATCH_GRANT] = "RETAINED_SHARED"
    elif defect == "missing-resume-grant":
        receipt["grant_status"].pop(RESUME_GRANT)
    else:
        store.rows["policy_grants"][RESUME_GRANT]["status"] = "ACTIVE"
    gate = operator.OperatorRequestGate(scope_for(operator, "reviewer"), store)
    assert check(gate, "GET", ATTEMPT_PATH) is None
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "POST", REVIEW, review_body())


def test_only_the_bound_independent_reviewer_can_read_evidence_and_submit_review(operator, store, closed_attempt):
    review = review_body()
    gate = operator.OperatorRequestGate(scope_for(operator, "reviewer"), store)
    assert check(gate, "GET", ATTEMPT_PATH) is None
    assert check(gate, "GET", f"/api/v1/artifacts/{ARTIFACT}/download") is None
    assert check(gate, "POST", REVIEW, review) == review
    for method, path, body in (("GET", f"/api/v1/artifacts/{FOREIGN_ARTIFACT}/download", None),
                               ("GET", f"/api/v1/attempts/{OTHER_CLAIM}", None),
                               ("POST", REVIEW, {**review, "evidence_refs": [FOREIGN_ARTIFACT]}),
                               ("POST", CLAIM, claim_body()),
                               ("POST", HOST + "/results", owned_body(attempt_id=ATTEMPT, trace_id=RUN))):
        with pytest.raises(operator.OperatorRequestDenied):
            check(gate, method, path, body)
    for field in ("provider_session_id", "agent_id"):
        identity = {**REVIEWER, field: WORKER[field]}
        non_independent = operator.OperatorRequestGate(scope_for(operator, "reviewer", identity=identity), store)
        with pytest.raises(operator.OperatorRequestDenied):
            check(non_independent, "POST", REVIEW, {**review, "identity": identity})

    store.rows["artifacts"][ARTIFACT]["host_identity"] = dict(REVIEWER)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "GET", f"/api/v1/artifacts/{ARTIFACT}/download")


@pytest.mark.parametrize("path", [ATTEMPT_PATH + "?x=1", ATTEMPT_PATH + "?", ATTEMPT_PATH + "#fragment",
                                 ATTEMPT_PATH + "/", ATTEMPT_PATH.upper(), ATTEMPT_PATH.replace("/v1", "//v1"),
                                 ATTEMPT_PATH.replace("/v1", "/%76%31"), ATTEMPT_PATH.replace("/v1", "/./v1"),
                                 "http://127.0.0.1" + ATTEMPT_PATH, ATTEMPT_PATH.replace("/v1", "\\v1")])
def test_ambiguous_request_target_is_rejected_before_store_reads(operator, store, path):
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "GET", path)
    assert store.reads == []


@pytest.mark.parametrize("raw", [b'{"identity":{},"identity":{}}', b'{"a":{"x":1,"x":2}}',
                                b'{"number":NaN}', b'{"number":1e10000}', b'[]', b'\xff', b'{'])
def test_ambiguous_or_invalid_json_is_rejected_before_store_reads(operator, store, raw):
    gate = operator.OperatorRequestGate(scope_for(operator), store)
    with pytest.raises(operator.OperatorRequestDenied):
        gate.authorize_request("POST", CLAIM, raw)
    assert store.reads == []


def test_request_budget_expiry_and_raw_body_limit_apply_before_store_reads(operator, store):
    expired = operator.OperatorRequestGate(scope_for(operator, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)), store)
    with pytest.raises(operator.OperatorRequestDenied):
        check(expired, "GET", TASK_PATH)
    gate = operator.OperatorRequestGate(scope_for(operator, max_requests=1), store)
    raw = json.dumps({**claim_body(), "padding": "x" * operator.MAX_BODY_BYTES}).encode()
    with pytest.raises(operator.OperatorRequestDenied):
        gate.authorize_request("POST", CLAIM, raw)
    with pytest.raises(operator.OperatorRequestDenied):
        check(gate, "GET", TASK_PATH)
    assert store.reads == []
