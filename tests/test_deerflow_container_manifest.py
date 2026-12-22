from dataclasses import replace
from uuid import uuid4

import pytest

from adapters.executors.deerflow.container_profile import ContainerProfile
from packages.contracts.deerflow_context import canonical, digest
from scripts.master_deerflow_manifest_probe import grant
from services.control_plane.store import Store
from tests.test_deerflow_worker import bridge


LINUX = "deerflow.dedicated_linux_container"
WINDOWS = "deerflow.dedicated_windows_job"
IMAGE = "sha256:" + "a" * 64
ATTEMPT_TEMPLATE = "00000000-0000-0000-0000-000000000000"
INSTANCE_TEMPLATE = "00000000-0000-0000-0000-000000000001"


def execution_manifest():
    template = ContainerProfile(IMAGE, ATTEMPT_TEMPLATE, INSTANCE_TEMPLATE)
    return {
        "schema_version": "deerflow-execution-manifest/v1",
        "image_id": IMAGE,
        "deerflow_commit": "ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4",
        "profile_version": "deerflow-container-v1",
        "profile_template_sha256": digest(canonical({
            "image_id": IMAGE, "create_args": template.create_args(), "image_env": [],
        })),
        "build_manifest_sha256": "c" * 64,
        "tool_versions": {"python": "3.12.15", "deerflow_harness": "2.3.0-dev",
                          "deerflow_extension_api": "0.2.13", "uvicorn": "0.46.0"},
    }


def capability_payload(tools):
    return {
        "identity": {"harness": "test", "agent_id": "synthetic-execution-version", "provider_session_id": str(uuid4())},
        "model": "fixture", "tools": tools, "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE",
        "cancel": "UNVERIFIED", "resume": "UNVERIFIED", "events": "UNVERIFIED",
        "workspace": "synthetic manifest fixture", "permission_coverage": "PARTIAL",
        "permission_gaps": ["fixture only"], "source_refs": ["tests/test_deerflow_container_manifest.py"],
    }


def make_task(post, *, context=False):
    project = post("/api/v1/projects", {"title": "Release manifest fixture", "goal": "Verify isolated versions."})
    task = {"title": "Run synthetic release fixture", "description": "Return a synthetic receipt.", "permissions": ["deerflow"]}
    if context:
        task["deerflow_context"] = "work-order/v1"
    planned, = post(f"/api/v1/projects/{project['project_id']}/plan", {"tasks": [task]})["tasks"]
    return planned


def claim_linux(bridge, *, context=False):
    worker, gateway, _, _, post = bridge
    declared = {**capability_payload([LINUX]), "execution_manifest": execution_manifest()}
    cap = post("/api/v2/host/capabilities", declared)
    task = make_task(post, context=context)
    request = {"identity": declared["identity"], "capability_id": cap["capability_id"],
               "idempotency_key": "manifest-claim"}
    order = worker.claim(task["task_id"], request)
    return worker, gateway, order, post, request, declared["execution_manifest"]


def approve_linux(worker, order, manifest, *, include_manifest=True):
    params = {"model_name": "fixture", "prompt_sha256": digest(order.task_input["description"])}
    if include_manifest:
        params["deerflow_execution_manifest_sha256"] = digest(canonical(manifest))
    context = order.task_input.get("deerflow_context")
    if context:
        params.update(deerflow_context_version="work-order/v1", deerflow_context_sha256=context["sha256"])
    return grant(worker.kernel, order.model_dump(mode="json"), "run", params)


def registration(order, manifest):
    profile = ContainerProfile(manifest["image_id"], order.attempt_id, str(uuid4()))
    intent = {"instance_id": profile.instance_id, "image_id": profile.image_id,
              "profile_sha256": digest(canonical({"image_id": profile.image_id, "create_args": profile.create_args(),
                                                  "image_env": sorted(profile.image_env)})),
              "profile_template_sha256": manifest["profile_template_sha256"],
              "execution_manifest_sha256": digest(canonical(manifest)), "limit_ms": 60_000}
    if context := order.task_input.get("deerflow_context"):
        intent["context_manifest_sha256"] = context["sha256"]
    return intent


def fence_for(order):
    return order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})


def test_manifest_rejects_new_linux_capability_without_release_binding(bridge):
    worker, _, _, _, _ = bridge
    assert worker.kernel.post("/api/v2/host/capabilities", json=capability_payload([LINUX])).status_code == 422


@pytest.mark.parametrize(("key", "value"), [
    ("image_id", "fixture:latest"), ("deerflow_commit", "a" * 40), ("profile_version", "other-profile"),
    ("tool_versions", {"python": "3.12.15"}), ("unknown", "unapproved-field"),
])
def test_manifest_rejects_malformed_version_declarations(bridge, key, value):
    worker, _, _, _, _ = bridge
    payload = {**capability_payload([LINUX]), "execution_manifest": {**execution_manifest(), key: value}}
    assert worker.kernel.post("/api/v2/host/capabilities", json=payload).status_code == 422


def test_manifest_rejects_new_mixed_capability(bridge):
    worker, _, _, _, _ = bridge
    payload = {**capability_payload([WINDOWS, LINUX]), "execution_manifest": execution_manifest()}
    assert worker.kernel.post("/api/v2/host/capabilities", json=payload).status_code == 422


def test_manifest_preserves_legacy_capability_and_team_serialization(bridge):
    worker, _, base, _, post = bridge
    payload = capability_payload([WINDOWS])
    old = post("/api/v2/host/capabilities", payload)
    assert "execution_manifest" not in old["declaration"]
    assert post("/api/v2/host/capabilities", payload) == old
    team = worker.kernel.get(f"/api/v2/host/projects/{base.project_id}/team",
                             params={"capability_id": old["capability_id"]}).json()
    assert team["capability"] == old["declaration"]


def test_manifest_legacy_linux_declaration_replays_but_cannot_claim_new_work(bridge):
    worker, _, _, _, post = bridge
    payload = capability_payload([WINDOWS])
    old = post("/api/v2/host/capabilities", payload)
    old["declaration"]["tools"] = [LINUX, WINDOWS]
    Store().update("host_capabilities", old["capability_id"], {"declaration": old["declaration"]})
    payload["tools"] = [LINUX, WINDOWS]
    assert post("/api/v2/host/capabilities", payload) == old
    task = make_task(post)
    rejected = worker.kernel.post(f"/api/v2/host/tasks/{task['task_id']}/claim", json={
        "identity": payload["identity"], "capability_id": old["capability_id"], "idempotency_key": "legacy-new-claim",
    })
    assert rejected.status_code == 409


@pytest.mark.parametrize("context", [False, True], ids=["narrow", "scoped"])
def test_manifest_claim_freezes_release_without_widening_context(bridge, context):
    worker, _, order, _, request, manifest = claim_linux(bridge, context=context)
    pin = {"snapshot": manifest, "sha256": digest(canonical(manifest))}
    assert order.task_input["deerflow_execution_manifest"] == pin
    assert worker.claim(order.task_id, request) == order
    if context:
        frozen = order.task_input["deerflow_context"]
        assert frozen["snapshot"]["execution_manifest_sha256"] == pin["sha256"]
        assert frozen["sha256"] == digest(canonical(frozen["snapshot"]))
    else:
        assert "deerflow_context" not in order.task_input


def test_manifest_grant_must_cover_linux_release(bridge):
    worker, _, order, _, _, manifest = claim_linux(bridge)
    approve_linux(worker, order, manifest, include_manifest=False)
    dispatch = f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch"
    payload = {**fence_for(order), "model_name": "fixture", "phase": "prepare"}
    assert worker.kernel.post(dispatch, json=payload).status_code == 403
    approve_linux(worker, order, manifest)
    assert worker.kernel.post(dispatch, json=payload).status_code == 200


@pytest.mark.parametrize("field", ["image_id", "profile_template_sha256", "execution_manifest_sha256", "context_manifest_sha256"])
def test_manifest_registration_rejects_version_substitution(bridge, field):
    worker, _, order, post, _, manifest = claim_linux(bridge, context=True)
    approve_linux(worker, order, manifest)
    fence = fence_for(order)
    post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch", {**fence, "model_name": "fixture", "phase": "prepare"})
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-container"
    identity = registration(order, manifest)
    changed = ("sha256:" if field == "image_id" else "") + "f" * 64
    assert worker.kernel.post(prefix, json={**fence, **identity, field: changed}).status_code == 409
    assert not Store().get("attempts", order.attempt_id).get("deerflow_container")
    valid = post(prefix, {**fence, **identity})
    assert valid["execution_manifest_sha256"] == identity["execution_manifest_sha256"]
    assert post(prefix, {**fence, **identity}) == valid


def test_manifest_dispatch_rechecks_running_container_release(bridge):
    worker, gateway, order, post, _, manifest = claim_linux(bridge)
    approve_linux(worker, order, manifest)
    fence = fence_for(order)
    dispatch = f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch"
    payload = {**fence, "model_name": "fixture"}
    post(dispatch, {**payload, "phase": "prepare"})
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-container"
    identity = registration(order, manifest)
    post(prefix, {**fence, **identity})
    observed = post(prefix + "/observe", {**fence, "instance_id": identity["instance_id"], "image_id": IMAGE,
                    "profile_sha256": identity["profile_sha256"], "container_id": "d" * 64, "state": "running"})
    assert worker.kernel.post(dispatch, json=payload).status_code == 200
    Store().update("attempts", order.attempt_id, {"deerflow_container": {**observed, "execution_manifest_sha256": "f" * 64}})
    assert worker.kernel.post(dispatch, json=payload).status_code == 409
    assert gateway.calls == []


def test_manifest_profile_template_excludes_attempt_and_instance():
    profile = ContainerProfile(IMAGE, str(uuid4()), str(uuid4()))
    other = replace(profile, attempt_id=str(uuid4()), instance_id=str(uuid4()))
    assert profile.create_args() != other.create_args()
    assert profile.template_sha256() == other.template_sha256() == execution_manifest()["profile_template_sha256"]
    assert replace(other, image_env=("LANG=C.UTF-8",)).template_sha256() != profile.template_sha256()
