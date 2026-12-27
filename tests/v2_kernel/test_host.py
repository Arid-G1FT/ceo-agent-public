import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "host.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "never-kimi.json"))
    def forbidden(*args, **kwargs):
        pytest.fail("Host path must never invoke Kimi")
    monkeypatch.setattr("services.control_plane.main.run_kimi", forbidden)
    monkeypatch.setattr("services.control_plane.main.execute_kimi", forbidden)
    with TestClient(create_app()) as value:
        yield value
    assert not (tmp_path / "never-kimi.json").exists()


def identity(agent="worker", session=None):
    return {"harness": "codex", "provider_session_id": session or f"session-{agent}", "agent_id": agent}


def capability(client, agent="worker", session=None):
    response = client.post("/api/v2/host/capabilities", json={
        "identity": identity(agent, session), "model": "Host Simulator", "tools": ["text"],
        "sessions": "SUPPORTED", "subagents": "SUPPORTED", "cancel": "COOPERATIVE",
        "resume": "CONTEXT_RESTORE", "events": "PARTIAL", "workspace": "isolated-test",
        "permission_coverage": "PARTIAL", "permission_gaps": ["native tools outside gateway"],
        "source_refs": ["tests/v2_kernel/test_host.py"],
    })
    assert response.status_code == 201, response.text
    return response.json()


def setup_work(client):
    cap = capability(client)
    project = client.post("/api/v1/projects", json={"title": "host-test", "goal": "生成中文简报"}).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    task = plan["tasks"][0]
    response = client.post(f"/api/v2/host/tasks/{task['task_id']}/claim", json={
        "capability_id": cap["capability_id"], "identity": identity(), "idempotency_key": "claim",
    })
    assert response.status_code == 201, response.text
    return project, task, response.json()


def result(order):
    return {"attempt_id": order["attempt_id"], "identity": order["identity"],
            "lease_id": order["lease_id"], "fencing_token": order["fencing_token"],
            "idempotency_key": "result", "status": "SUBMITTED", "summary": "中文简报",
            "artifacts": [{"name": "简报.md", "content": "目标明确。证据可追溯。未经人工抽验。"}],
            "evidence": [{"artifact_index": 0, "statement": "包含目标、证据与限制"}], "trace_id": "sim-trace"}


def test_host_close_loop_idempotency_hashes_and_independent_review(client):
    project, task, order = setup_work(client)
    assert order["permission_gaps"]
    assert not order["memory_refs"]
    submitted = client.post("/api/v2/host/results", json=result(order))
    assert submitted.status_code == 201, submitted.text
    saved = submitted.json()
    assert saved["usage"] == {"status": "UNAVAILABLE", "input_tokens": None, "output_tokens": None, "source_ref": None}
    assert client.post("/api/v2/host/results", json=result(order)).json() == saved
    artifact = Store().get("artifacts", saved["artifact_ids"][0])
    assert artifact["sha256"] == hashlib.sha256(Path(artifact["storage_path"]).read_bytes()).hexdigest()
    assert artifact["attempt_id"] == order["attempt_id"]
    review = {"identity": identity(), "evidence_refs": saved["evidence_ids"], "conclusion": "PASSED",
              "trace_id": "self", "idempotency_key": "self"}
    self_review = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json=review)
    assert self_review.status_code == 201
    assert self_review.json()["reviewer_type"] == "AGENT_SELF_REVIEW"
    assert Store().get("tasks", task["task_id"])["status"] == "UNVERIFIED"
    capability(client, "reviewer")
    review.update(identity=identity("reviewer"), trace_id="independent", idempotency_key="independent")
    checked = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json=review)
    assert checked.status_code == 201, checked.text
    assert Store().get("tasks", task["task_id"])["status"] == "DONE"
    assert Store().get("projects", project["project_id"])["status"] == "COMPLETED"
    assert checked.json()["review_note"] == "未经人工抽验"


def test_download_returns_only_the_submitted_bytes_after_review(client):
    _, task, order = setup_work(client)
    body = result(order)
    saved = client.post("/api/v2/host/results", json=body).json()
    artifact_id = saved["artifact_ids"][0]
    url = f"/api/v1/artifacts/{artifact_id}/download"
    original = body["artifacts"][0]["content"].encode()
    assert client.get(url).content == original  # preview before review is still available
    capability(client, "reviewer")
    review = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json={
        "identity": identity("reviewer"), "evidence_refs": saved["evidence_ids"], "conclusion": "PASSED",
        "trace_id": "independent", "idempotency_key": "independent",
    })
    assert review.status_code == 201
    db = Store()
    path = Path(db.get("artifacts", artifact_id)["storage_path"])
    delivered = client.get(url)
    assert delivered.status_code == 200 and delivered.content == original
    assert "attachment" in delivered.headers["content-disposition"]
    path.write_bytes(original.replace("明确".encode(), "待定".encode()))
    changed = client.get(url)
    assert changed.status_code == 409
    assert "content-disposition" not in changed.headers
    assert "待定" not in changed.text and str(path) not in changed.text
    path.unlink()
    missing = client.get(url)
    assert missing.status_code == 404 and "content-disposition" not in missing.headers
    assert str(path) not in missing.text
    path.write_bytes(original)
    assert client.get(url).content == original
    assert db.get("tasks", task["task_id"])["status"] == "DONE"


def test_submission_requires_evidence_for_each_artifact_before_closing_attempt(client):
    _, task, order = setup_work(client)
    body = result(order)
    body["artifacts"].append({"name": "index.txt", "content": "简报.md"})
    body["evidence"].append({"artifact_index": 0, "statement": "第一份文件说明了抽验状态"})
    url = "/api/v2/host/results"
    rejected = client.post(url, json=body)
    assert rejected.status_code == 422
    assert "each artifact" in rejected.json()["detail"]
    assert "artifact_index 1" in rejected.json()["detail"]
    assert not Store().list("host_results")
    assert not Store().list("artifacts")

    body["evidence"].append({"artifact_index": 1, "statement": "索引列出第一份文件名"})
    submitted = client.post(url, json=body)
    assert submitted.status_code == 201, submitted.text
    saved = submitted.json()
    assert len(saved["artifact_ids"]) == 2
    assert client.post(url, json=body).json() == saved
    capability(client, "reviewer")
    review = {"identity": identity("reviewer"), "evidence_refs": saved["evidence_ids"],
              "conclusion": "PASSED", "trace_id": "checked", "idempotency_key": "checked"}
    checked = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json=review)
    assert checked.status_code == 201, checked.text
    assert Store().get("tasks", task["task_id"])["status"] == "DONE"


def test_native_v2_declare_and_review_payload_shapes(client):
    _, task, order = setup_work(client)
    declaration = Store().list("host_capabilities")[0]["declaration"]
    reviewer = {**identity("native-reviewer"), "harness": "dsh"}
    declaration["identity"] = reviewer
    flattened = {**declaration, **declaration["identity"]}
    del flattened["identity"]
    assert client.post("/api/v2/host/capabilities", json=flattened).status_code == 422
    assert len(Store().list("host_capabilities")) == 1
    assert client.post("/api/v2/host/capabilities", json=declaration).status_code == 201

    saved = client.post("/api/v2/host/results", json=result(order)).json()
    url = f"/api/v2/host/attempts/{order['attempt_id']}/review"
    body = {"identity": reviewer, "evidence_refs": saved["evidence_ids"],
            "conclusion": "PASSED", "trace_id": "native-review", "idempotency_key": "native-review"}
    assert client.post(url, json={**body, "findings": ["verified"]}).status_code == 422
    assert not Store().list("host_reviews")
    assert Store().get("tasks", task["task_id"])["status"] == "UNVERIFIED"
    assert client.post(url, json={**body, "findings": [{"severity": "info", "reason": "verified"}]}).status_code == 201
    assert Store().get("tasks", task["task_id"])["status"] == "DONE"


@pytest.mark.parametrize("field,value", [("fencing_token", "old"), ("lease_id", "old"),
                                         ("identity", identity("imposter")), ("status", "DONE")])
def test_invalid_result_rejected_without_artifact(client, field, value):
    _, _, order = setup_work(client)
    body = result(order)
    body[field] = value
    assert client.post("/api/v2/host/results", json=body).status_code in (403, 409, 422)
    assert Store().list("artifacts") == []


def test_cancel_late_output_and_single_execution_owner(client):
    _, task, order = setup_work(client)
    other = capability(client, "other")
    assert client.post(f"/api/v2/host/tasks/{task['task_id']}/claim", json={
        "identity": identity("other"), "capability_id": other["capability_id"],
        "idempotency_key": "second"}).status_code == 409
    assert client.post(f"/api/v2/host/attempts/{order['attempt_id']}/cancel", json={
        "reason": "acceptance cancellation"}).status_code == 200
    assert client.post("/api/v2/host/results", json=result(order)).status_code == 409
    assert Store().list("artifacts") == []
    assert Store().get("attempts", order["attempt_id"])["status"] == "CANCELLED"


@pytest.mark.parametrize("case", ["blocking", "same-session", "wrong-evidence", "tampered-artifact"])
def test_unverified_reviews_cannot_finish(client, case):
    _, task, order = setup_work(client)
    saved = client.post("/api/v2/host/results", json=result(order)).json()
    reviewer = identity("reviewer", "session-worker" if case == "same-session" else None)
    capability(client, "reviewer", reviewer["provider_session_id"])
    if case == "tampered-artifact":
        artifact = Store().get("artifacts", saved["artifact_ids"][0])
        Path(artifact["storage_path"]).write_text("tampered", encoding="utf-8")
    body = {"identity": reviewer, "evidence_refs": ["other"] if case == "wrong-evidence" else saved["evidence_ids"],
            "conclusion": "PASSED", "trace_id": "review", "idempotency_key": "review",
            "findings": [{"severity": "high", "message": "not sufficient"}] if case == "blocking" else []}
    response = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json=body)
    assert response.status_code in (201, 409)
    assert Store().get("tasks", task["task_id"])["status"] == "UNVERIFIED"


def test_legacy_paths_cannot_bypass_host_review_or_start_kimi(client):
    _, task, order = setup_work(client)
    assert client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"}).status_code == 409
    assert client.post(f"/api/v1/attempts/{order['attempt_id']}/reviews/auto").status_code == 409
    saved = client.post("/api/v2/host/results", json=result(order)).json()
    response = client.post(f"/api/v1/attempts/{order['attempt_id']}/reviews", json={
        "reviewer_type": "AGENT_SELF_REVIEW", "reviewer_id": "pretend", "status": "AI_REVIEWED",
        "evidence_refs": saved["evidence_ids"]})
    assert response.status_code == 409


def test_legacy_callback_and_cancel_cannot_fabricate_host_results_or_cleanup(client):
    _, task, order = setup_work(client)
    response = client.post(f"/api/v1/attempts/{order['attempt_id']}/callbacks", json={
        "fencing_token": order['fencing_token'], "provider_event_id": "bypass", "status": "SUBMITTED"})
    assert response.status_code == 409, response.text
    assert Store().get('attempts', order['attempt_id'])['status'] == 'RUNNING'
    assert client.post(f"/api/v1/tasks/{task['task_id']}/cancel").status_code == 200
    cancelled = Store().get('attempts', order['attempt_id'])
    assert cancelled['cleanup_status'] == 'UNAVAILABLE'
    assert cancelled['fencing_token'] != order['fencing_token']
    assert client.post('/api/v2/host/results', json=result(order)).status_code == 409


def test_invalid_ancestor_plan_rejected_without_partial_writes(client):
    project = client.post('/api/v1/projects', json={'title': 'invalid ancestor', 'goal': 'validate'}).json()
    response = client.post(f"/api/v2/host/projects/{project['project_id']}/plan", json={
        'nodes': [{'key': key, 'parent': parent, 'title': key, 'profile': 'workflow_worker', 'mission': 'm', 'reason': 'r'} for key, parent in [('child', 'parent'), ('parent', 'unknown')]],
        'tasks': [{'key': 't', 'node': 'child', 'title': 't', 'description': 't'}]})
    assert response.status_code == 422
    assert not Store().list('tasks') and not Store().list('responsibility_nodes')


@pytest.mark.parametrize('case', ['paused-project', 'revoked-node', 'unknown-severity', 'cross-harness-self'])
def test_review_fail_closed_for_invalid_context_or_findings(client, case):
    project, task, order = setup_work(client)
    saved = client.post('/api/v2/host/results', json=result(order)).json()
    reviewer = identity('reviewer')
    capability(client, 'reviewer')
    if case == 'paused-project':
        Store().update('projects', project['project_id'], {'status': 'PAUSED'})
    if case == 'revoked-node':
        Store().update('responsibility_nodes', task['node_id'], {'status': 'REVOKED'})
    if case == 'cross-harness-self':
        reviewer = {**identity(), 'harness': 'dsh'}
        declaration = Store().list('host_capabilities')[0]['declaration']
        assert client.post('/api/v2/host/capabilities', json={**declaration, 'identity': reviewer}).status_code == 201
    body = {'identity': reviewer, 'evidence_refs': saved['evidence_ids'], 'conclusion': 'PASSED',
            'trace_id': 'review', 'idempotency_key': case,
            'findings': [{'severity': 'high ', 'message': '阻断问题'}] if case == 'unknown-severity' else []}
    response = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json=body)
    assert response.status_code in (201, 403, 409, 422), response.text
    assert Store().get('tasks', task['task_id'])['status'] != 'DONE'
    assert Store().get('projects', project['project_id'])['status'] != 'COMPLETED'


@pytest.mark.parametrize('secret', [{'api_key': 'synthetic-test-value'}, {'note': '密码：synthetic'}, {'note': '-----BEGIN PRIVATE KEY-----'}])
def test_host_rejects_secret_before_artifact_or_event_write(client, secret):
    _, _, order = setup_work(client)
    body = result(order)
    body['events'] = [{'event_id': 'secret', 'type': 'trace', 'entity_id': order['attempt_id'], 'payload': secret}]
    response = client.post('/api/v2/host/results', json=body)
    assert response.status_code == 422
    assert 'synthetic' not in response.text
    assert Store().list('artifacts') == Store().list('host_results') == []


def test_uncontrolled_capability_cannot_hide_native_permission_gap(client):
    declaration = capability(client)['declaration']
    declaration.update(identity=identity('uncontrolled'), permission_coverage='KERNEL_GATEWAY', permission_gaps=[])
    assert client.post('/api/v2/host/capabilities', json=declaration).status_code == 422


def test_host_restart_requires_observed_heartbeat_and_preserves_owner(client):
    _, _, order = setup_work(client)
    db = Store()
    db.recover_hanging_attempts()
    attempt = db.get('attempts', order['attempt_id'])
    assert attempt['status'] == 'RUNNING' and attempt['reconciliation_status'] == 'PENDING'
    proof = {key: order[key] for key in ('identity', 'lease_id', 'fencing_token')}
    proof.update(source_ref='native-session-observation', lease_seconds=600)
    response = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/heartbeat", json=proof)
    assert response.status_code == 200, response.text
    assert response.json()['identity'] == order['identity']
    assert db.get('attempts', order['attempt_id'])['reconciliation_status'] == 'RECONCILED'
    assert db.get('attempts', order['attempt_id'])['heartbeat_source'] == 'native-session-observation'
    proof['identity'] = identity('other')
    assert client.post(f"/api/v2/host/attempts/{order['attempt_id']}/heartbeat", json=proof).status_code == 403
    proof['identity'] = order['identity']
    db.update('attempts', order['attempt_id'], {'lease_expires_at': '2020-01-01T00:00:00+00:00'})
    assert client.post(f"/api/v2/host/attempts/{order['attempt_id']}/heartbeat", json=proof).status_code == 409


def test_concurrent_claim_has_one_owner_and_conflicting_result_is_rejected(client):
    from concurrent.futures import ThreadPoolExecutor
    cap = capability(client)
    project = client.post('/api/v1/projects', json={'title': 'concurrent', 'goal': 'one owner'}).json()
    task = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()['tasks'][0]
    def acquire(key):
        return client.post(f"/api/v2/host/tasks/{task['task_id']}/claim", json={
            'capability_id': cap['capability_id'], 'identity': identity(), 'idempotency_key': key})
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(acquire, ['a', 'b']))
    assert sorted(r.status_code for r in replies) == [201, 409]
    order = next(r.json() for r in replies if r.status_code == 201)
    saved = client.post('/api/v2/host/results', json=result(order))
    assert saved.status_code == 201
    assert client.post('/api/v2/host/results', json={**result(order), 'summary': 'conflicting'}).status_code == 409
    assert len(Store().list('artifacts')) == 1


def test_host_audit_records_native_provenance_without_fake_or_estimated_usage(client):
    project, _, order = setup_work(client)
    saved = client.post('/api/v2/host/results', json=result(order)).json()
    audit = Store().audit(project['project_id'])
    assert audit['provider_mode'] == 'NATIVE_HOST'
    assert audit['host_results'][0]['response'] == saved
    assert audit['host_work_orders'][0]['order']['identity'] == order['identity']
    assert audit['native_usage'][0]['status'] == 'UNAVAILABLE'
    assert audit['real_provider_requests'] == audit['real_provider_tokens'] == 0


def test_manifest_and_expired_lease_and_conflicting_duplicate(client):
    project, task, order = setup_work(client)
    manifest = client.get(f"/api/v2/host/projects/{project['project_id']}/team",
                          params={"capability_id": capability(client)["capability_id"]}).json()
    assert {node["node_id"] for node in manifest["nodes"]} == {task["node_id"]}
    assert manifest["tasks"][0]["task_id"] == task["task_id"]
    Store().update("attempts", order["attempt_id"], {"lease_expires_at": "2020-01-01T00:00:00+00:00"})
    assert client.post("/api/v2/host/results", json=result(order)).status_code == 409
    assert Store().list("artifacts") == []


def test_host_plan_separates_tree_from_dag_and_rejects_invalid_plan_atomically(client):
    project = client.post("/api/v1/projects", json={"title": "team", "goal": "two workers join"}).json()
    body = {"nodes": [
        {"key": "manager", "title": "负责人", "profile": "project_manager", "mission": "协调", "reason": "并行汇总"},
        {"key": "a", "parent": "manager", "title": "A", "profile": "workflow_worker", "mission": "分析A", "reason": "独立来源A"},
        {"key": "b", "parent": "manager", "title": "B", "profile": "workflow_worker", "mission": "分析B", "reason": "独立来源B"}],
        "tasks": [{"key": "a", "node": "a", "title": "A", "description": "分析A"},
                  {"key": "b", "node": "b", "title": "B", "description": "分析B"},
                  {"key": "join", "node": "manager", "title": "汇总", "description": "综合A/B", "dependencies": ["a", "b"]}]}
    bad = {**body, "tasks": [{**body["tasks"][0], "dependencies": ["missing"]}]}
    assert client.post(f"/api/v2/host/projects/{project['project_id']}/plan", json=bad).status_code == 422
    assert not Store().list("tasks") and not Store().list("responsibility_nodes")
    response = client.post(f"/api/v2/host/projects/{project['project_id']}/plan", json=body)
    assert response.status_code == 201, response.text
    plan = response.json()
    assert len(plan["nodes"]) == 3 and len(plan["tasks"]) == 3
    assert plan["tasks"][2]["node_id"] == plan["nodes"][0]["node_id"]
    assert plan["nodes"][1]["parent_node_id"] == plan["nodes"][0]["node_id"]


def test_kickoff_report_is_default_read_only_and_frozen(client):
    project = client.post("/api/v1/projects", json={
        "title": "Alpha <script>alert(1)</script>", "goal": "Initial goal",
        "constraints": ["Synthetic inputs only"], "expected_deliverables": ["Example report"],
    }).json()
    pid = project["project_id"]
    plan_url = f"/api/v2/host/projects/{pid}/plan"
    assert client.get(f"/api/v2/host/projects/{pid}/kickoff-report").status_code == 404
    nodes = [
        {"key": k, "parent": p, "title": k, "profile": profile, "mission": f"{k} mission", "reason": "split"}
        for k, p, profile in [
            ("lead", None, "project_manager"), ("stream", "lead", "workflow_worker"),
            ("worker", "stream", "workflow_worker"), ("review", "lead", "independent_reviewer"),
        ]
    ]
    tasks = [
        {"key": k, "node": "worker", "title": f"Task {k}", "description": k, "dependencies": deps}
        for k, deps in [("start", []), ("a", ["start"]), ("b", ["start"]), ("join", ["a", "b"])]
    ]
    planned = client.post(plan_url, json={"nodes": nodes, "tasks": tasks})
    assert planned.status_code == 201, planned.text
    info = planned.json()["kickoff_report"]
    assert info == client.get(f"/api/v1/projects/{pid}").json()["metadata"]["kickoff_report"]
    page = client.get(info["url"])
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    for label in ("L1 · lead", "L2 · stream", "L3 · worker", "L2 · review", "Task a", "Task b",
                  "Task join", "Initial goal", "Synthetic inputs only", "Example report", info["revision"]):
        assert label in page.text
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text
    assert client.patch(f"/api/v1/projects/{pid}", json={"goal": "different", "metadata": {}}).status_code == 200
    assert client.get(info["url"]).text == page.text
    db = Store()
    assert not any(db.list(name) for name in ("attempts", "decisions", "grants", "host_work_orders"))
