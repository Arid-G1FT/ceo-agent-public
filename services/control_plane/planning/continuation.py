"""Opt-in same-project continuation. Owner commands only; no host or publication bypass."""
from datetime import timedelta
import json
import re

from packages.contracts.schemas import now
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from services.coordinator.core import require_local
from . import participant, persist, require


def enabled(db):
    from .drafts import workflow41
    require(db.backend == "sqlite" and workflow41(), "Workflow 4.1 is disabled", 403)


def design_gate_defer(db, pid, objection, expected_version, reason, method):
    """Keep a TEST objection visible, but schedule its proof after a candidate exists."""
    from . import live, panel
    enabled(db)
    reason = reason.strip()
    require(0 < len(reason) <= 1000, "defer reason required", 422)
    reject_secret(reason)
    require(method in ("ANDROID_PHYSICAL", "OWNER_OBSERVED_PHYSICAL"), "physical test method required", 422)
    with db.transaction():
        locked(db)
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        live(db, state)
        require("direct" in state and state["stage"] == "PROPOSE" and not state["pending"]
                and state["version"] == expected_version, "design version changed")
        item = next((x for x in state["blockers"] if x["id"] == objection), None)
        require(item and item["issue"] == "TEST" and objection in panel.unresolved(state),
                "only an unresolved TEST may be deferred", 422)
        item["candidate_gate"] = {"reason": reason, "after": "IMPLEMENTATION_CANDIDATE", "method": method}
        persist(db, state, "WORKFLOW_TEST_DEFERRED_TO_CANDIDATE", objection=objection)
        return {"project_id": pid, "objection": objection, "status": "DEFERRED_NOT_PASSED"}


def request(db, pid, expected_version, plan, assignments, test_targets=None):
    from services.control_plane import governance, host
    from . import delivery
    enabled(db)
    reject_secret([plan, assignments, test_targets])
    proposal = host.PlanProposal.model_validate(plan)
    nodes, tasks = host.validate_plan(proposal)
    test_targets = test_targets or {}
    with db.transaction():
        locked(db)
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        project = get(db, "projects", pid)
        require("direct" in state and state["stage"] == "ACTIVE" and not state["revoked"]
                and project["status"] == "COMPLETED"
                and not state.get("continuation"), "accepted text design required")
        delivery.reviewed(db, state)
        require(set(assignments) == tasks.keys(), "every task requires an assigned worker", 422)
        deferred = {item["id"] for item in state["blockers"] if item.get("candidate_gate")}
        require(set(test_targets) == deferred, "assign each deferred test to a candidate task")
        for pair in test_targets.values():
            require(isinstance(pair, dict) and set(pair) == {"candidate", "acceptance"}
                    and all(isinstance(key, str) and key in tasks for key in pair.values())
                    and pair["candidate"] in tasks[pair["acceptance"]].dependencies,
                    "test must gate a downstream acceptance task for that candidate", 422)
        for key, task in tasks.items():
            receiver = assignments[key]
            cap = participant(db, receiver)
            rule = task.charter
            require(receiver not in (state["spec"]["lead"], state["spec"]["reviewer"])
                    and cap["identity"]["harness"] == "codex", "independent Codex worker required", 403)
            require(rule and rule.network == "deny" and rule.tools is not None
                    and set(rule.tools) <= {"text", "files"}
                    and set(rule.tools) <= set(cap["tools"]) and rule.harness == "codex"
                    and not rule.require_native_receipt and not task.routing_policy
                    and not task.deerflow_context and not task.deerflow_output_files and not task.deerflow_output_limits,
                    "only scoped, offline managed work is supported", 403)
            require(set(nodes[task.node].permissions) == set(rule.tools)
                    and bool(nodes[task.node].acceptance), "task scope and acceptance required", 422)
            if rule.write or rule.read:
                require("files" in rule.tools and
                        {"native_files", "native_tools", "native_network"} <= set(rule.require)
                        and set(rule.require) <= governance.proof_for(db, cap).get("verified", {}).keys(),
                        "verified host file, tool, and network controls required", 403)
        body = proposal.model_dump(mode="json")
        snapshot = {"project_id": pid, "design": state["decision"], "plan": body,
                    "assignments": assignments, "test_targets": test_targets}
        stamp = fingerprint(snapshot)
        old = state.get("continuation_request")
        if old and old["digest"] == stamp:
            return old
        require(state["version"] == expected_version, "design changed; refresh before requesting phase")
        ticket = {**snapshot, "digest": stamp, "status": "AWAITING_OWNER"}
        state["continuation_request"] = ticket
        persist(db, state, "WORKFLOW_IMPLEMENTATION_REQUESTED", digest=stamp)
        return ticket


def approve(db, pid, digest):
    from services.control_plane import host
    enabled(db)
    with db.transaction():
        locked(db)
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        if state.get("continuation"):
            require(state["continuation"]["digest"] == digest, "stale phase approval")
            return state["continuation"]["receipt"]
        ticket = state.get("continuation_request")
        require(ticket and ticket["digest"] == digest and not state["revoked"]
                and state["stage"] == "ACTIVE" and ticket["design"] == state["decision"]
                and get(db, "projects", pid)["status"] == "COMPLETED", "stale phase approval")
        plan = host.PlanProposal.model_validate(ticket["plan"])
        result = host.apply_plan(db, pid, plan, continuation_digest=digest)
        bindings = {}
        task_ids = {}
        from .delivery import task_stamp
        for definition, row in zip(plan.tasks, result["tasks"], strict=True):
            tid = row["task_id"]
            task_ids[definition.key] = tid
            from .project_channel import contact
            row = db.update("tasks", tid, {"planning": {"decision": digest, "version": 1},
                                           "workflow_contact": contact(db, ticket["assignments"][definition.key])})
            handoff = {"receiver": ticket["assignments"][definition.key], "decision": digest,
                       "version": 1, "handoff": "Approved offline implementation; no publication"}
            bindings[tid] = {"stamp": task_stamp(db, row, handoff), "handoff": handoff}
        receipt = {"project_id": pid, "digest": digest, "task_ids": task_ids}
        state["continuation"] = {"digest": digest, "bindings": bindings, "receipt": receipt,
                                 "expires": (now() + timedelta(hours=24)).isoformat(),
                                 "gates": {key: {kind: task_ids[value] for kind, value in pair.items()}
                                           for key, pair in ticket["test_targets"].items()},
                                 "verified": {}}
        persist(db, state, "WORKFLOW_IMPLEMENTATION_APPROVED", digest=digest, task_ids=task_ids)
        return receipt


def confirm_plan(db, pid, body, digest):
    enabled(db)
    state = get(db, "planning_cases", pid)
    ticket = state.get("continuation_request")
    require(ticket and ticket["digest"] == digest and not state.get("continuation")
            and not state["revoked"] and state["stage"] == "ACTIVE"
            and ticket["design"] == state["decision"]
            and body.model_dump(mode="json") == ticket["plan"], "unapproved continuation")


def binding(db, state, task, receiver):
    from .delivery import task_stamp
    phase = state.get("continuation") or {}
    item = phase.get("bindings", {}).get(task["task_id"])
    if item is None:
        return None
    enabled(db)
    require_local(db, task["project_id"])
    from datetime import datetime
    require(not state["revoked"] and now() < datetime.fromisoformat(phase["expires"]), "phase authorization expired", 403)
    require(receiver == item["handoff"]["receiver"] and task_stamp(db, task, item["handoff"]) == item["stamp"],
            "phase authority or task changed", 403)
    return item


def confirm_test(db, pid, objection, attempt_id, evidence_id, artifact_sha256, method, run_reference,
                 candidate_revision, config_sha256, device_label):
    """Owner attests a specific submitted candidate, not a preview or another build."""
    from services.control_plane import governance
    enabled(db)
    with db.transaction():
        locked(db)
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        phase = state.get("continuation") or {}
        target = phase.get("gates", {}).get(objection)
        require(target and not state["revoked"] and get(db, "projects", pid)["status"] == "ACTIVE",
                "unknown or inactive deferred test")
        gate = next(i["candidate_gate"] for i in state["blockers"] if i["id"] == objection)
        require(method == gate["method"] and isinstance(run_reference, str)
                and 0 < len(run_reference.strip()) <= 200, "candidate evidence method or reference mismatch", 422)
        require(all(isinstance(v, str) for v in (candidate_revision, config_sha256, device_label))
                and re.fullmatch(r"[a-f0-9]{12,64}", candidate_revision)
                and re.fullmatch(r"[a-f0-9]{64}", config_sha256)
                and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{1,23}", device_label),
                "candidate revision, configuration digest and device alias required", 422)
        reject_secret([run_reference, device_label])
        task = get(db, "tasks", target["candidate"])
        attempt = get(db, "attempts", attempt_id)
        evidence = get(db, "evidence", evidence_id)
        artifact = get(db, "artifacts", evidence["artifact_id"])
        require(task["attempt_ids"][-1:] == [attempt_id] and task["status"] == "DONE"
                and attempt["status"] == "SUBMITTED" and evidence_id in attempt["evidence_ids"]
                and artifact["sha256"] == artifact_sha256, "not evidence for current candidate")
        governance.host_artifact_bytes(artifact, attempt, task)
        try:
            manifest = json.loads(evidence["statement"])
        except (ValueError, TypeError, KeyError):
            manifest = None
        require(isinstance(manifest, dict) and manifest == {"candidate_revision": candidate_revision,
                                                           "config_sha256": config_sha256},
                "candidate evidence manifest does not match attested build and configuration", 422)
        phase["verified"][objection] = {"attempt_id": attempt_id, "evidence_id": evidence_id,
                                         "artifact_sha256": artifact_sha256, "method": method,
                                         "run_reference": run_reference.strip(), "candidate_revision": candidate_revision,
                                         "configuration_sha256": config_sha256, "device_alias": device_label}
        persist(db, state, "WORKFLOW_CANDIDATE_TEST_ATTESTED", objection=objection, attempt_id=attempt_id)
        return {"project_id": pid, "objection": objection, "attempt_id": attempt_id}


def require_tests(db, task, attempt):
    from . import case_for
    state = case_for(db, task["project_id"])
    phase = (state or {}).get("continuation") or {}
    for key, pair in phase.get("gates", {}).items():
        if pair["acceptance"] == task["task_id"]:
            item = phase["verified"].get(key, {})
            candidate = get(db, "tasks", pair["candidate"])
            require(candidate["status"] == "DONE" and candidate["attempt_ids"][-1:] == [item.get("attempt_id")]
                    and pair["candidate"] in task["dependencies"],
                    "current candidate test evidence requires owner attestation")
            observed = get(db, "evidence", item["evidence_id"])
            artifact = get(db, "artifacts", observed["artifact_id"])
            require(artifact["sha256"] == item["artifact_sha256"], "candidate changed after test attestation")
