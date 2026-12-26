import hashlib
import secrets
from types import SimpleNamespace

import pytest


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.delenv("CEO_AGENT_DB_EXISTING_ONLY", raising=False)
    monkeypatch.delenv("CEO_AGENT_OWNER_RETURN_RECEIPTS", raising=False)
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "kernel.db"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_WORKSPACES", str(tmp_path / "workspaces"))
    monkeypatch.setenv("CEO_AGENT_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "provider-ledger.json"))
    proof = secrets.token_urlsafe(32)
    monkeypatch.setenv("CEO_AGENT_DSH_HOST_SHA256", hashlib.sha256(proof.encode()).hexdigest())

    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app
    from services.control_plane.store import Store

    client = TestClient(create_app())
    db = Store()
    base = "/api/v2/host"

    def post(path, body, status=None):
        headers = {"X-CEO-DSH-Proof": proof} if path.endswith(("/route-reserve", "/route-settle")) else {}
        r = client.post(path if path.startswith("/api/") else base + path, json=body, headers=headers)
        if status is not None:
            assert r.status_code == status, r.text
        else:
            assert r.is_success, r.text
        return r.json()

    def cap(name, harness="codex", **changes):
        return post("/capabilities", {
            "identity": {"harness": harness, "agent_id": name, "provider_session_id": f"session-{name}"},
            "model": "test-model", "tools": ["files", "text"], "workspace": "isolated",
            "sessions": "SUPPORTED", "subagents": "UNVERIFIED", "cancel": "COOPERATIVE",
            "resume": "CONTEXT_RESTORE", "events": "PARTIAL", "permission_coverage": "PARTIAL",
            "permission_gaps": ["NATIVE_UNGOVERNED"], "source_refs": ["synthetic-test"],
            **changes,
        })

    def project(*specs):
        pid = post("/api/v1/projects", {"title": "Verification", "goal": "verify a record"})["project_id"]
        nodes, tasks = [], []
        for spec in specs:
            name = spec["key"]
            nodes.append({"key": name, "profile": "workflow_worker", "title": name,
                          "mission": name, "reason": "delivery", "permissions": ["files", "text", "release"],
                          "budget": {"requests": 5, "tokens": 2000}})
            tasks.append({"node": name, "title": name, "description": "work", **spec})
        plan = post(f"/projects/{pid}/plan", {"nodes": nodes, "tasks": tasks})
        return SimpleNamespace(id=pid, tasks={t["title"]: t["task_id"] for t in plan["tasks"]},
                               nodes={n["title"]: n["node_id"] for n in plan["nodes"]})

    def claim(task, actor, key="take", status=201, **extra):
        return post(f"/tasks/{task}/claim", {"capability_id": actor["capability_id"],
                    "identity": actor["declaration"]["identity"], "idempotency_key": key, **extra}, status)

    def lease(order):
        return {k: order[k] for k in ("identity", "lease_id", "fencing_token")}

    def command(order, verb, status=None, **extra):
        return post(f"/attempts/{order['attempt_id']}/{verb}", {**lease(order), **extra}, status)

    def submit(order, content="payload", status=201, *, name="proof.txt", artifact=None, **extra):
        return post("/results", {**lease(order), "attempt_id": order["attempt_id"],
                    "idempotency_key": "deliver", "status": "SUBMITTED", "summary": "result",
                    "artifacts": [{"name": name, "content": content, **(artifact or {})}],
                    "evidence": [{"artifact_index": 0, "statement": "verified"}],
                    "trace_id": "trace", **extra}, status)

    def review(res, reviewer="independent", verdict="PASSED"):
        identity = cap(reviewer)["declaration"]["identity"]
        return post(f"/attempts/{res['attempt_id']}/review", {"identity": identity,
                    "idempotency_key": reviewer, "conclusion": verdict, "trace_id": "review",
                    "evidence_refs": res["evidence_ids"]})

    yield SimpleNamespace(db=db, client=client, post=post, cap=cap, project=project, claim=claim, proof=proof,
                          lease=lease, command=command, submit=submit, review=review, tmp=tmp_path)
    client.close()
