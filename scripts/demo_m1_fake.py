"""Run the two M1 demos against a real local HTTP server; never calls Kimi."""
import argparse
import hashlib
import json
import urllib.request
from pathlib import Path


def request(base, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        payload = response.read().decode()
        return {"status": response.status, "method": method, "path": path, "response": json.loads(payload)}


def run_demo(base, name, complex_project):
    calls = []

    def call(method, path, body=None):
        result = request(base, method, path, body)
        calls.append(result)
        return result["response"]

    project = call("POST", "/api/v1/projects", {
        "title": name,
        "goal": "Research, implement and independently review a local deliverable" if complex_project else "Produce one simulated local deliverable",
        "expected_deliverables": ["Fake Artifact with Evidence and independent Review"],
    })
    project_id = project["project_id"]
    plan_body = {"complex": True, "tasks": [
        {"title": "Research", "description": "Collect simulated source notes"},
        {"title": "Build", "description": "Build simulated deliverable", "dependencies": [0]},
        {"title": "Review", "description": "Check simulated deliverable", "dependencies": [1]},
    ]} if complex_project else {}
    plan = call("POST", f"/api/v1/projects/{project_id}/plan", plan_body)
    completed = []
    for task in plan["tasks"]:
        attempt = call("POST", f"/api/v1/tasks/{task['task_id']}/attempts", {"provider": "fake"})
        evidence = call("POST", f"/api/v1/attempts/{attempt['attempt_id']}/evidence", {
            "artifact_id": attempt["artifact_ids"][0],
            "statement": "SIMULATED ONLY: local Fake output; not a real Kimi result.",
        })
        call("POST", f"/api/v1/attempts/{attempt['attempt_id']}/reviews", {
            "reviewer_type": "KIMI_AI", "reviewer_id": "independent-m1-demo-reviewer",
            "status": "AI_REVIEWED", "evidence_refs": [evidence["evidence_id"]],
            "findings": [{"severity": "INFO", "statement": "未经人工抽验；Fake 身份与 Evidence 绑定已核对。"}],
        })
        completed.append({"task_id": task["task_id"], "attempt_id": attempt["attempt_id"], "receipt": attempt["receipt"]})
    events = call("GET", f"/api/v1/projects/{project_id}/events")
    audit = call("GET", f"/api/v1/projects/{project_id}/audit/export")
    artifacts = []
    for artifact in audit["artifacts"]:
        path = Path(artifact["storage_path"])
        actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual_sha256 == artifact["sha256"]
        artifacts.append({"artifact_id": artifact["artifact_id"], "sha256": actual_sha256, "storage_path": str(path)})
    assert all(task["status"] == "DONE" for task in audit["tasks"])
    assert audit["provider_mode"] == "FAKE_SIMULATED_ONLY"
    assert audit["real_provider_requests"] == 0
    return {
        "demo": name, "mode": plan["mode"], "project_id": project_id,
        "simulated_only": True, "real_kimi_requests": 0,
        "completed_attempts": completed, "artifact_sha256_verified": artifacts,
        "event_count": len(events["items"]), "latest_cursor": events["latest_cursor"],
        "final_task_statuses": [task["status"] for task in audit["tasks"]],
        "http_calls": calls, "audit_export": audit,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if not args.base.startswith("http://127.0.0.1:"):
        raise SystemExit("M1 demo permits only http://127.0.0.1")
    health = request(args.base, "GET", "/health")
    result = {
        "server": args.base, "health": health,
        "provider_policy": "FAKE ONLY — SIMULATED ONLY — no real Kimi invocation",
        "demos": [
            run_demo(args.base, "M1 simple single-agent demo", False),
            run_demo(args.base, "M1 complex three-node DAG demo", True),
        ],
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "health": health,
        "output": str(output.resolve()),
        "demos": [{key: demo[key] for key in ("demo", "mode", "project_id", "real_kimi_requests", "event_count", "final_task_statuses")} for demo in result["demos"]],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
