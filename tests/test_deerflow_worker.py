import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from services.control_plane.main import create_app
from services.control_plane.store import Store


class Gateway(DeerFlowThreads):
    """An isolated transport fixture. It makes no model requests."""

    def __init__(self):
        self.calls = []
        self.messages = []
        self.journal = []
        self.delay_terminal = False
        self.run_id = str(uuid4())
        self.status = "running"

    def create(self, attempt_id):
        self.calls.append(("create", attempt_id))

    def submit_run(self, attempt_id, prompt, model_name):
        self.calls.append(("run", attempt_id, prompt, model_name))
        return self.get_run(attempt_id, self.run_id)

    def get_run(self, attempt_id, run_id):
        assert run_id == self.run_id
        self.observed_attempt = attempt_id
        return {"thread_id": attempt_id, "run_id": run_id, "status": self.status, "llm_call_count": 1,
                "total_input_tokens": 11, "total_output_tokens": 7, "total_tokens": 18}

    def _request(self, method, path):
        attempt_id = self.observed_attempt
        prefix = f"/api/threads/{attempt_id}/runs/{self.run_id}/events?"
        if method == "GET" and path.startswith(prefix):
            from urllib.parse import parse_qs
            args = parse_qs(path[len(prefix):])
            after = int(args.get("after_seq", ["0"])[0])
            rows = self.journal
            if not rows and not self.delay_terminal and self.status in ("success", "error", "timeout", "interrupted"):
                rows = [{"thread_id": attempt_id, "run_id": self.run_id, "seq": 1, "event_type": "run.terminal",
                         "content": self.status, "created_at": "2026-11-18T10:01:05Z"}]
            return [row for row in rows if row["seq"] > after][:int(args["limit"][0])]
        assert (method, path) == ("GET", f"/api/threads/{attempt_id}/runs/{self.run_id}/messages?limit=16")
        return {"data": self.messages, "has_more": False}


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "kernel.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    gateway = Gateway()
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        def post(path, body):
            res = client.post(path, json=body)
            res.raise_for_status()
            return res.json()

        identity = {"harness": "test", "agent_id": "fixture", "provider_session_id": "fixture-session"}
        capability = post("/api/v2/host/capabilities", {"identity": identity, "model": "fixture",
            "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED",
            "events": "UNVERIFIED", "workspace": "isolated fixture", "permission_coverage": "PARTIAL",
            "permission_gaps": ["fixture only"], "source_refs": ["test_deerflow_worker.py"]})
        project = post("/api/v1/projects", {"title": "synthetic task", "goal": "verify a run receipt"})
        plan = post(f"/api/v2/host/projects/{project['project_id']}/plan", {
            "nodes": [{"key": "node", "title": "worker", "profile": "workflow_worker", "mission": "verify",
                       "reason": "synthetic", "permissions": ["deerflow"]}],
            "tasks": [{"key": "task", "node": "node", "title": "receipt", "description": "Return a synthetic receipt."}],
        })
        task_id = plan["tasks"][0]["task_id"]
        worker = DeerFlowWorker(client, gateway, "fixture")
        order = worker.claim(task_id, {"identity": identity, "capability_id": capability["capability_id"],
                                       "idempotency_key": "fixture"})

        def grant():
            action = {"capability": "deerflow", "actions": ["run"], "resource_path": f"deerflow/{task_id}",
                      "params": {"model_name": "fixture", "prompt_sha256": hashlib.sha256(
                          b"Return a synthetic receipt.").hexdigest()}}
            decision = post("/api/v1/decisions", {"project_id": project["project_id"], "requested_action": action})
            post(f"/api/v1/decisions/{decision['decision_id']}/approve", {})
            return post("/api/v1/permissions/grants", {
                "decision_id": decision["decision_id"], "node_id": plan["nodes"][0]["node_id"]})

        yield worker, gateway, order, grant, post


def test_run_requires_live_fence_and_exact_approval(bridge):
    worker, gateway, order, grant, post = bridge
    with pytest.raises(PermissionError):
        worker.start(order)
    grant()
    with pytest.raises(RuntimeError, match="409"):
        worker.start(order.model_copy(update={"fencing_token": "stale"}))
    post("/api/v1/system/pause", {"enabled": False})
    with pytest.raises(PermissionError):
        worker.start(order)
    assert gateway.calls == []


def test_receipt_from_authorized_order_waits_for_independent_review(bridge):
    worker, gateway, order, grant, _ = bridge
    grant()
    tampered = order.model_copy(update={"task_input": {"description": "unapproved text"}})
    started = worker.start(tampered)
    assert gateway.calls == [("create", order.attempt_id), ("run", order.attempt_id, "Return a synthetic receipt.", "fixture")]
    with pytest.raises(ValueError, match="terminal"):
        worker.submit_receipt(order, started["run_id"])
    gateway.status = "success"
    result = worker.submit_receipt(order, started["run_id"])
    assert worker.submit_receipt(order, started["run_id"]) == result
    assert result["status"] == "SUBMITTED"
    assert result["usage"]["input_tokens"] == 11
    artifact = Store().get("artifacts", result["artifact_ids"][0])
    stored = json.loads(Path(artifact["storage_path"]).read_text(encoding="utf-8"))
    assert stored["run_id"] == started["run_id"] and stored["status"] == "success"
    assert "unapproved text" not in json.dumps(stored)
    assert Store().get("tasks", order.task_id)["status"] == "UNVERIFIED"


def test_dispatch_pins_the_checked_grant_before_gateway_send(bridge, monkeypatch):
    worker, gateway, order, grant, _ = bridge
    approval = grant()
    send = gateway.submit_run
    def observe(*args):
        attempt = Store().get("attempts", order.attempt_id)
        assert attempt["deerflow_grant_id"] == approval["grant_id"]
        work = Store().get("host_work_orders", order.attempt_id)["order"]
        assert work["grant_refs"] == [approval["grant_id"]]
        return send(*args)
    monkeypatch.setattr(gateway, "submit_run", observe)
    run = worker.start(order)
    assert worker.start(order) == run
    worker.model_name = "different"
    with pytest.raises(PermissionError):
        worker.start(order)
    assert len(gateway.calls) == 4


def journal_row(order, gateway, seq, kind, content):
    raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return {"thread_id": order.attempt_id, "run_id": gateway.run_id, "seq": seq, "event_type": kind,
            "content": content, "content_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "created_at": "2026-11-18T10:01:02.000Z", "metadata": {"private": "never copy me"}}


def execution_events(order):
    return [item for item in Store().events(order.project_id, limit=1000)["items"]
            if item["event_type"] == "DEERFLOW_RUN_EVENT"]


def test_poll_and_terminal_receipt_publish_only_owned_incremental_event_digests(bridge):
    worker, gateway, order, grant, _ = bridge
    grant()
    run = worker.start(order)
    gateway.journal = [journal_row(order, gateway, 1, "run.start", {"secret": "never copy me"})]
    worker.poll(order, run["run_id"])
    first, = execution_events(order)
    assert first["payload"]["attempt_id"] == order.attempt_id
    assert first["payload"]["run_id"] == gateway.run_id
    assert first["payload"]["content_sha256"] == gateway.journal[0]["content_sha256"]
    assert first["payload"]["occurred_at"].startswith("2026-11-18T10:01:02")
    gateway.journal += [journal_row(order, gateway, seq, "llm.ai.response", f"never copy me {seq}")
                        for seq in range(2, 144)]
    gateway.journal.append(journal_row(order, gateway, 148, "custom.private-tag", "never copy me"))
    gateway.journal.append(journal_row(order, gateway, 149, "run.terminal", "success"))
    gateway.status = "success"
    result = worker.submit_receipt(order, run["run_id"])
    assert worker.submit_receipt(order, run["run_id"]) == result
    events = execution_events(order)
    assert len(events) == len({row["event_id"] for row in events}) == len(gateway.journal)
    assert [row["payload"]["seq"] for row in events] == [row["seq"] for row in gateway.journal]
    assert events[-2]["payload"]["event_type"] == "other" and events[-1]["payload"]["event_type"] == "run.terminal"
    assert "never copy me" not in json.dumps(events) and "custom.private-tag" not in json.dumps(events)
    assert Store().get("attempts", order.attempt_id)["deerflow_event_cursor"] == 149


@pytest.mark.parametrize("bad", ["thread_id", "run_id", "event_type", "content_sha256", "created_at", "seq"])
def test_invalid_upstream_event_page_leaves_no_result_or_events(bridge, bad):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    row = journal_row(order, gateway, 2, "run.end", "sensitive output")
    if bad == "seq":
        gateway.journal = [row, row]
    else:
        row[bad] = {"thread_id": str(uuid4()), "run_id": str(uuid4()), "event_type": "include private text",
                    "content_sha256": "0" * 64, "created_at": "invalid"}[bad]
        gateway.journal = [row]
    with pytest.raises(ValueError):
        worker.submit_receipt(order, gateway.run_id)
    assert not execution_events(order)
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"


def test_event_observation_rejects_wrong_owner_and_stale_reader_resumes(bridge, monkeypatch):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.journal = [journal_row(order, gateway, 1, "run.start", "fixture")]
    original = gateway.event_page
    def concurrent_reader(attempt_id, run_id, cursor):
        page = original(attempt_id, run_id, cursor)
        if cursor == 0:
            owner = worker._run_owner(order, run_id)
            path = f"/api/v2/host/attempts/{attempt_id}/deerflow-events"
            proposed = {**owner, "after_seq": 0, "events": page}
            for changes, status in (({"run_id": str(uuid4())}, 409), ({"fencing_token": "invalid"}, 409),
                    ({"after_seq": 2}, 409), ({"events": [{**page[0], "raw": "private"}]}, 422)):
                assert worker.kernel.post(path, json={**proposed, **changes}).status_code == status
            assert worker.kernel.post(path, json=proposed).status_code == 200
            gateway.journal.append(journal_row(order, gateway, 2, "run.end", "fixture"))
        return page
    monkeypatch.setattr(gateway, "event_page", concurrent_reader)
    worker.poll(order, gateway.run_id)
    assert [event["payload"]["seq"] for event in execution_events(order)] == [1, 2]


def test_terminal_state_preceding_buffer_flush_waits_for_final_journal_event(bridge, monkeypatch):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    gateway.delay_terminal = True
    fetch = gateway.event_page
    reads = []
    def delayed(attempt_id, run_id, after_seq):
        reads.append(after_seq)
        if len(reads) == 2:
            assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"
            gateway.journal.append(journal_row(order, gateway, 3, "run.terminal", "success"))
        return fetch(attempt_id, run_id, after_seq)
    monkeypatch.setattr(gateway, "event_page", delayed)
    assert worker.submit_receipt(order, gateway.run_id)["status"] == "SUBMITTED"
    assert reads == [0, 0]
    assert execution_events(order)[-1]["payload"]["event_type"] == "run.terminal"


def test_missing_terminal_journal_preserves_claim_for_retry(bridge, monkeypatch):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    gateway.delay_terminal = True
    monkeypatch.setattr("adapters.executors.deerflow.worker.JOURNAL_SETTLE_SECONDS", 0)
    with pytest.raises(TimeoutError, match="retry the same Run"):
        worker.submit_receipt(order, gateway.run_id)
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"
    assert not Store().list("artifacts")
    gateway.delay_terminal = False
    assert worker.submit_receipt(order, gateway.run_id)["status"] == "SUBMITTED"


@pytest.mark.parametrize("accepted", [True, False])
def test_event_sync_deadline_also_bounds_full_pages_and_cursor_conflicts(bridge, monkeypatch, accepted):
    from types import SimpleNamespace
    from adapters.executors.deerflow import worker as module
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    clock = [0.0]
    cursors = []

    def page(attempt_id, run_id, cursor):
        cursors.append(cursor)
        assert len(cursors) <= 3, "journal sync escaped its deadline"
        clock[0] += 6
        return [journal_row(order, gateway, seq, "run.start", "fixture")
                for seq in range(cursor + 1, cursor + 1 + module.EVENT_PAGE_SIZE)]

    def receipt(path, body):
        return {"accepted": accepted, "cursor": body["after_seq"] + module.EVENT_PAGE_SIZE,
                "terminal_seen": False}

    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None))
    monkeypatch.setattr(gateway, "event_page", page)
    monkeypatch.setattr(worker, "_post", receipt)
    with pytest.raises(TimeoutError, match="retry the same Run"):
        worker._sync_events(order.attempt_id, worker._run_owner(order, gateway.run_id), {}, "running")
    assert cursors == [0, module.EVENT_PAGE_SIZE]


def test_model_error_or_unobserved_usage_cannot_be_a_successful_result(bridge):
    worker, gateway, order, grant, _ = bridge
    grant()
    run = worker.start(order)
    gateway.status = "error"
    result = worker.submit_receipt(order, run["run_id"])
    assert result["status"] == "FAILED"
    assert not result["artifact_ids"] and not result["evidence_ids"]
    assert Store().get("tasks", order.task_id)["status"] == "UNVERIFIED"


def message(order, gateway, seq, text, caller="lead_agent"):
    return {"thread_id": order.attempt_id, "run_id": gateway.run_id, "seq": seq, "category": "message",
            "event_type": "llm.ai.response", "metadata": {"caller": caller}, "content": {
                "type": "ai", "content": text, "tool_calls": [], "additional_kwargs": {}}}


def test_read_synthetic_output_and_submit_exact_marker(bridge):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    marker = "DF_SAMPLE_7341"
    gateway.messages = [message(order, gateway, 1, "unrelated earlier content"), message(order, gateway, 2, marker),
                        message(order, gateway, 3, "unrelated title", "middleware:title")]
    result = worker.submit_receipt(order, gateway.run_id, expected_marker=marker)
    assert result == worker.submit_receipt(order, gateway.run_id, expected_marker=marker)
    assert len(result["artifact_ids"]) == len(result["evidence_ids"]) == 2
    output = Store().get("artifacts", result["artifact_ids"][1])
    assert Path(output["storage_path"]).read_text(encoding="utf8") == marker
    source = Store().get("evidence", result["evidence_ids"][1])
    assert source["artifact_id"] == output["artifact_id"] and "seq=2" in source["statement"]


@pytest.mark.parametrize("shape", ["wrong_run", "wrong_thread", "later_different", "tool_call", "hidden",
                                    "model_fallback", "subagent", "arbitrary_output", "nonmonotonic"])
def test_unattributed_or_nonfinal_output_is_not_submitted(bridge, shape):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    marker = "DF_SAMPLE_7341" if shape != "arbitrary_output" else "arbitrary output"
    row = message(order, gateway, 7, marker)
    gateway.messages = [row]
    if shape == "wrong_run":
        row["run_id"] = str(uuid4())
    elif shape == "wrong_thread":
        row["thread_id"] = str(uuid4())
    elif shape == "later_different":
        gateway.messages.append(message(order, gateway, 8, marker + " EXTRA"))
    elif shape == "nonmonotonic":
        gateway.messages.append(message(order, gateway, 6, marker))
    elif shape == "tool_call":
        row["content"]["tool_calls"] = [{"name": "some_tool"}]
    elif shape == "hidden":
        row["content"]["additional_kwargs"]["hide_from_ui"] = True
    elif shape == "model_fallback":
        row["content"]["additional_kwargs"]["deerflow_error_fallback"] = True
    elif shape == "subagent":
        row["metadata"]["caller"] = "subagent:other"
    with pytest.raises(ValueError):
        worker.submit_receipt(order, gateway.run_id, expected_marker=marker)
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"
    assert Store().list("artifacts") == []


@pytest.mark.parametrize("case", ["matched", "wrong_id", "wrong_name", "wrong_event", "wrong_caller",
                                  "subagent_call", "duplicate", "tool_last", "failed_tool"])
def test_callerless_tool_result_requires_preceding_lead_tool_call(bridge, case):
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    marker = "DF_SAMPLE_7341"
    lead = message(order, gateway, 3, "", "subagent:other" if case == "subagent_call" else "lead_agent")
    lead["content"]["tool_calls"] = [{"id": "call-1", "name": "lookup_demo", "args": {}}]
    tool = {**lead, "event_type": "other" if case == "wrong_event" else "llm.tool.result", "seq": 4,
            "metadata": {"caller": "unknown"} if case == "wrong_caller" else {},
            "content": {"type": "tool", "tool_call_id": "another" if case == "wrong_id" else "call-1",
                        "name": "other" if case == "wrong_name" else "lookup_demo", "content": marker,
                        "status": "error" if case == "failed_tool" else "success"}}
    gateway.messages = [lead, tool]
    if case == "duplicate":
        gateway.messages.append({**tool, "seq": 5})
    if case != "tool_last":
        gateway.messages.append(message(order, gateway, 6, marker))
    if case == "matched":
        saved = worker.submit_receipt(order, gateway.run_id, expected_marker=marker)
        proof = Store().get("evidence", saved["evidence_ids"][1])
        assert "seq=6" in proof["statement"]
    else:
        with pytest.raises(ValueError):
            worker.submit_receipt(order, gateway.run_id, expected_marker=marker)
        assert Store().list("artifacts") == []


def test_worker_fences_before_interrupt_and_reconciles_retry(bridge, monkeypatch):
    worker, gateway, order, grant, _ = bridge
    grant()
    run_id = worker.start(order)["run_id"]
    assert Store().get("attempts", order.attempt_id)["deerflow_run_id"] == run_id
    calls = []
    def interrupt(attempt, run):
        current = Store().get("attempts", attempt)
        assert current["status"] == "CANCELLED" and current["fencing_token"] != order.fencing_token
        calls.append(run)
        if len(calls) == 1:
            raise ConnectionError("network unavailable")
        gateway.status = "interrupted"
        return 204
    monkeypatch.setattr(gateway, "cancel_run", interrupt, raising=False)
    with pytest.raises(ConnectionError):
        worker.cancel(order, run_id)
    assert Store().get("attempts", order.attempt_id)["cleanup_status"] == "UNAVAILABLE"
    recovered = worker.poll(order, run_id)
    assert recovered["status"] == "interrupted"
    assert worker.cancel(order, run_id) == recovered
    assert calls == [run_id, run_id]
    current = Store().get("attempts", order.attempt_id)
    assert current["deerflow_cancellation"] == {"run_id": run_id, "gateway_status": "interrupted", "cancel_http": 204}
    assert current["cleanup_status"] == "UNAVAILABLE"


def test_external_cancel_polled_by_worker_and_owned_cleanup_scoped(bridge):
    worker, gateway, order, grant, post = bridge
    grant()
    run_id = worker.start(order)["run_id"]
    with pytest.raises((RuntimeError, PermissionError, ValueError)):
        worker.cancel(order, str(uuid4()))
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"
    post(f"/api/v1/tasks/{order.task_id}/cancel", {})
    gateway.status = "interrupted"
    worker.poll(order, run_id)
    observation = {"pid": 12345, "exit_code": 0, "released_udp_port": 34999}
    worker.record_process_cleanup(order, run_id, observation)
    worker.record_process_cleanup(order, run_id, observation)
    attempt = Store().get("attempts", order.attempt_id)
    observed = attempt["deerflow_cancellation"]["process_exit"]
    assert observed["scope"] == "one_worker_observed_process"
    assert observed["assurance"] == "host_reported"
    assert observed["observation"] == observation and len(observed["sha256"]) == 64
    assert attempt["cleanup_status"] == "UNAVAILABLE"
    with pytest.raises(RuntimeError, match="409"):
        worker.record_process_cleanup(order, run_id, {**observation, "exit_code": 3})
    with pytest.raises(RuntimeError, match="409"):
        worker.record_process_cleanup(order.model_copy(update={"fencing_token": "different"}), run_id, observation)


def test_revoke_deerflow_node_invalidates_fence_without_inventing_cleanup(bridge):
    worker, gateway, order, grant, post = bridge
    grant()
    worker.start(order)
    post(f"/api/v1/responsibilities/{order.node_id}/revoke", {})
    attempt = Store().get("attempts", order.attempt_id)
    assert attempt["status"] == "CANCELLED" and attempt["fencing_token"] != order.fencing_token
    assert attempt["cleanup_status"] == "UNAVAILABLE"


def test_historical_unbound_run_offline_still_revokes_lease(bridge, monkeypatch):
    worker, gateway, order, _, _ = bridge
    original = gateway.get_run
    def offline(*args):
        raise ConnectionError("gateway offline")
    monkeypatch.setattr(gateway, "get_run", offline)
    with pytest.raises(ConnectionError):
        worker.cancel(order, gateway.run_id)
    current = Store().get("attempts", order.attempt_id)
    assert current["status"] == "CANCELLED" and current["fencing_token"] != order.fencing_token
    assert not current.get("deerflow_run_id")
    monkeypatch.setattr(gateway, "get_run", original)
    gateway.status = "interrupted"
    observed = worker.poll(order, gateway.run_id)
    assert observed["status"] == "interrupted"
    stored = Store().get("attempts", order.attempt_id)["deerflow_cancellation"]
    assert stored == {"run_id": gateway.run_id, "gateway_status": "interrupted"}
    assert gateway.calls == []


def test_operator_cancels_in_dispatch_gap_and_202_does_not_invent_completion(bridge, monkeypatch):
    worker, gateway, order, grant, post = bridge
    grant()
    send = gateway.submit_run
    def raced(*args):
        run = send(*args)
        post(f"/api/v2/host/attempts/{order.attempt_id}/cancel", {})
        return run
    monkeypatch.setattr(gateway, "submit_run", raced)
    monkeypatch.setattr(gateway, "cancel_run", lambda attempt, run: 202, raising=False)
    assert worker.start(order)["status"] == "running"
    current = Store().get("attempts", order.attempt_id)
    assert current["deerflow_cancellation"] == {"run_id": gateway.run_id, "gateway_status": "running", "cancel_http": 202}
    with pytest.raises(RuntimeError, match="409"):
        worker.record_process_cleanup(order, gateway.run_id, {"pid": 5, "exit_code": 0})
    assert "process_exit" not in Store().get("attempts", order.attempt_id)["deerflow_cancellation"]
    gateway.status = "interrupted"
    worker.poll(order, gateway.run_id)
    stored = Store().get("attempts", order.attempt_id)
    assert stored["deerflow_cancellation"]["gateway_status"] == "interrupted"
    assert stored["deerflow_cancellation"]["cancel_http"] == 202 and stored["cleanup_status"] == "UNAVAILABLE"
