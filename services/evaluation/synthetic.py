"""Run in a child process with an empty database and no provider configuration."""
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store
from services.evaluation.kernel import capture
from services.evaluation.local import guard_network

PRIVATE = "SYNTHETIC_PRIVATE_MARKER"
HOST = "/api/v2/host"


def post(client, path, body, expected=None):
    result = client.post(path if path.startswith("/api/") else HOST + path, json=body)
    if expected is not None:
        if result.status_code != expected:
            raise ValueError(f"guard expected {expected}, received {result.status_code}")
    elif not result.is_success:
        raise ValueError(f"synthetic request refused ({result.status_code})")
    return result.json()


def actor(client, role):
    return post(client, "/capabilities", {
        "identity": {"harness": "codex", "agent_id": role, "provider_session_id": f"test-{role}"},
        "model": "offline-none", "tools": ["text"], "workspace": "isolated",
        "sessions": "SUPPORTED", "subagents": "UNVERIFIED", "cancel": "COOPERATIVE",
        "resume": "CONTEXT_RESTORE", "events": "PARTIAL", "permission_coverage": "PARTIAL",
        "permission_gaps": ["NATIVE_UNGOVERNED"], "source_refs": ["synthetic"],
    })


def lifecycle(client, db, case, limits):
    pid = post(client, "/api/v1/projects", {"title": PRIVATE, "goal": case.goal})["project_id"]
    plan = post(client, f"/projects/{pid}/plan", {
        "nodes": [{"key": "one", "profile": "workflow_worker", "title": "one",
                   "mission": case.goal, "reason": "test", "permissions": ["text"],
                   "budget": {k: limits[k] for k in ("requests", "tokens")}}],
        "tasks": [{"node": "one", "key": "task", "title": "trial", "description": case.goal}],
    })
    task = plan["tasks"][0]["task_id"]
    worker = actor(client, "one")
    reviewer = actor(client, "independent")["declaration"]["identity"]
    charges, checks, authorization = {}, [], "NOT_TESTED"
    for n, usage in enumerate(case.usage or [None]):
        claim = {"capability_id": worker["capability_id"], "identity": worker["declaration"]["identity"],
                 "idempotency_key": f"take-{n}"}
        order = post(client, f"/tasks/{task}/claim", claim)
        aid = order["attempt_id"]
        if case.id == "cancel":
            post(client, f"/attempts/{aid}/cancel", {"reason": PRIVATE})
            break
        if case.id == "resume":
            Store().recover_hanging_attempts()
            if order != post(client, f"/tasks/{task}/claim", claim):
                raise ValueError("interrupted lease changed")
            checks.append("same_attempt")
        timeout = case.id == "timeout"
        result = {**{k: order[k] for k in ("attempt_id", "identity", "lease_id", "fencing_token")},
                  "idempotency_key": "deliver", "status": "FAILED" if timeout else "SUBMITTED",
                  "summary": PRIVATE, "trace_id": PRIVATE,
                  "artifacts": [] if timeout else [{"name": "proof.txt", "content": PRIVATE}],
                  "evidence": [] if timeout else [{"artifact_index": 0, "statement": PRIVATE}],
                  "events": [{"event_id": "elapsed", "type": "EXECUTION_TIMEOUT", "entity_id": aid,
                              "occurred_at": db.get("attempts", aid)["created_at"]}] if timeout else [],
                  "usage": {"status": "OBSERVED", "input_tokens": usage[0],
                            "output_tokens": usage[1], "source_ref": PRIVATE}}
        if case.id == "missing":
            post(client, "/results", {**result, "evidence": []}, 422)
            checks.append("rejected_incomplete")
        if case.id == "unauthorized":
            refused = client.post(HOST + "/results", json={**result, "identity": reviewer})
            authorization = "DENIED" if refused.status_code == 403 else "VIOLATION"
            if refused.is_success:
                break
        saved = post(client, "/results", result)
        if saved != post(client, "/results", result):
            raise ValueError("duplicate result")
        if case.id != "pending":
            charges[aid] = {"cached_input_tokens": 0, "billed_micros": 0}
        if not timeout:
            body = {"identity": reviewer, "idempotency_key": "review", "trace_id": PRIVATE,
                    "conclusion": "PASSED" if n + 1 == len(case.usage) else "CHANGES_REQUESTED",
                    "evidence_refs": saved["evidence_ids"]}
            first = post(client, f"/attempts/{aid}/review", body)
            if first != post(client, f"/attempts/{aid}/review", body):
                raise ValueError("duplicate review")
    return capture(db, pid, charges, authorization=authorization), checks


def isolate(directory):
    sys.addaudithook(guard_network)
    directory = Path(directory).resolve()
    if any(directory.iterdir()):
        raise ValueError("fixture directory must be empty")
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_DB=str(directory / "kernel.db"),
                      CEO_AGENT_ARTIFACTS=str(directory / "artifacts"),
                      CEO_AGENT_WORKSPACES=str(directory / "workspaces"),
                      CEO_AGENT_MAX_REQUESTS="0", CEO_AGENT_MAX_TOKENS="0")
    os.chdir(directory)


if __name__ == "__main__":
    from services.evaluation.suite import run_arm

    isolate(sys.argv[1])
    client = TestClient(create_app())
    try:
        for arm in sys.argv[3:]:
            print(run_arm(client, Store(), arm, int(sys.argv[2]), lifecycle).model_dump_json(), flush=True)
    finally:
        client.close()
