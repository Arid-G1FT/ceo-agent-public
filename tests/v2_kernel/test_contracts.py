import json
import sqlite3

import pytest
from pydantic import ValidationError


def test_result_rejects_done_and_fabricated_usage():
    from packages.contracts.v2 import ExecutionResult, HostIdentity, Usage
    identity = HostIdentity(harness="codex", provider_session_id="real-session", agent_id="worker")
    base = dict(attempt_id="a", identity=identity, fencing_token="f", lease_id="l",
                idempotency_key="r", summary="中文结果", trace_id="trace")
    assert ExecutionResult(status="SUBMITTED", **base).usage.status == "UNAVAILABLE"
    with pytest.raises(ValidationError):
        ExecutionResult(status="DONE", **base)
    with pytest.raises(ValidationError):
        Usage(status="UNAVAILABLE", input_tokens=100)
    with pytest.raises(ValidationError):
        HostIdentity(harness="codex", provider_session_id="", agent_id="worker")


def test_router_contract_and_bidirectional_mocks():
    from packages.contracts.v2 import RouteProposal, MessageInput, EventEnvelope
    from packages.contracts.v2_mock import MockCoordinator, MockKernel
    kernel = MockKernel()
    coordinator = MockCoordinator(kernel)
    for route in ("direct_answer", "memory_query", "tool_call", "schedule", "decision"):
        message = MessageInput(session_id="s", thread_id="t", content="你好", dedupe_key=route)
        proposal = RouteProposal(route=route, reason="explicit request", payload={})
        coordinator.dispatch(message, proposal)
    assert kernel.project_count == 0
    coordinator.dispatch(message, RouteProposal(route="project", reason="complex goal",
                         payload={"title": "目标", "goal": "中文简报"}))
    assert kernel.project_count == 1
    with pytest.raises(ValidationError):
        RouteProposal(route="guess", reason="unknown")
    event = EventEnvelope(event_id="e", type="coordinator.message", entity_id="m")
    assert EventEnvelope.model_validate_json(event.model_dump_json()) == event


def test_additive_migration_is_idempotent_and_preserves_legacy(tmp_path):
    from services.control_plane.store import Store
    from services.control_plane.v2_migration import migrate, V2_TABLES
    path = tmp_path / "legacy.sqlite3"
    db = Store(path)
    original = db.insert("memories", {"project_id": "old-project", "scope_type": "user",
                                     "statement": "旧项目偏好", "memory_id": "old-memory"})
    before = json.dumps(original, sort_keys=True)
    migrate(db)
    migrate(db)
    assert json.dumps(db.get("memories", "old-memory"), sort_keys=True) == before
    with sqlite3.connect(path) as sql:
        tables = {row[0] for row in sql.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(V2_TABLES) <= tables
    assert not db.list("coordinator_memories")
    assert db.insert("coordinator_sessions", {"session_id": "s", "harness": "codex",
        "provider_session_id": "native-s", "coordinator_id": "chief-of-staff"})["session_id"] == "s"
