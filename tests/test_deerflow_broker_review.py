"""Offline regressions for the DeerFlow Broker send gate and receipt recovery."""

import json
from uuid import uuid4

import pytest

from adapters.executors.kimi_code import provider
from tests.test_deerflow_broker_accounting import REQUEST, history
from tests.test_deerflow_provider_broker import CONTENT, book_state, case, complete


@pytest.fixture
def cached_before_settlement(case, monkeypatch):
    class SimulatedExit(BaseException):
        pass

    def stop_before_settlement(*args, **kwargs):
        raise SimulatedExit

    with monkeypatch.context() as patch:
        patch.setattr(provider, "settle", stop_before_settlement)
        with pytest.raises(SimulatedExit):
            complete(case)

    row, = book_state(case, requests=49, tokens=53870, reserved=True)
    assert row["broker_send_state"] == "SEND_STARTED"
    cache = case.runtime.directory / "provider-broker" / f"{REQUEST}.json"
    assert cache.is_file()
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases
    return cache


def test_reconcile_cached_usage_after_container_cleanup_and_revocation(case, cached_before_settlement, monkeypatch):
    case.kernel.attempt["status"] = "CANCELLED"
    case.kernel.attempt["deerflow_container"]["state"] = "REMOVED"
    case.kernel.deny_delivery = True

    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic container and Kernel are offline")

    monkeypatch.setattr(case.runtime, "start", unavailable)
    monkeypatch.setattr(case.kernel, "get", unavailable)
    monkeypatch.setattr(case.kernel, "post", unavailable)
    broker = case.api.HostTextBroker(case.kernel, case.order, case.runtime, case.sender)
    for _ in range(2):
        result = broker.reconcile(REQUEST)
        assert CONTENT not in repr(result) and "body_base64" not in repr(result)
        row, = book_state(case, requests=49, tokens=53882, reserved=False)
        assert (row["input_tokens"], row["output_tokens"], row["tokens"]) == (10, 2, 12)
        assert row["reconciliation_status"] == "SETTLED"
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases


@pytest.mark.parametrize("mismatch", ["attempt", "cache_binding"])
def test_reconcile_requires_the_original_attempt_and_cache_binding(case, cached_before_settlement, mismatch):
    order = case.order
    if mismatch == "attempt":
        order = order.model_copy(update={"attempt_id": str(uuid4())})
    else:
        cache = cached_before_settlement
        entry = json.loads(cache.read_bytes())
        entry["binding_sha256"] = "0" * 64
        cache.write_text(json.dumps(entry), encoding="utf-8")

    before = provider.load_ledger()
    with pytest.raises(case.api.BrokerError):
        case.api.HostTextBroker(case.kernel, order, case.runtime, case.sender).reconcile(REQUEST)
    assert provider.load_ledger() == before and case.history.read_bytes() == case.history_bytes
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases


def test_revocation_while_waiting_for_the_send_gate_prevents_http(case, monkeypatch):
    begin = provider.begin_broker_send

    def revoke_before_gate(*args, **kwargs):
        case.kernel.deny_send_at = 2
        return begin(*args, **kwargs)

    monkeypatch.setattr(provider, "begin_broker_send", revoke_before_gate)
    with pytest.raises(case.api.BrokerError):
        complete(case)
    assert case.sender.requests == []
    assert case.kernel.phases == ["send", "send"]
    row, = book_state(case, requests=49, tokens=53870, reserved=False)
    assert (row["process_started"], row["tokens"], row["reconciliation_status"]) == (False, 0, "SETTLED")


def test_cache_write_failure_settles_known_usage_once_and_denies_delivery(case, monkeypatch):
    def fail_cache_write(*args, **kwargs):
        raise OSError("synthetic cache write failure")

    monkeypatch.setattr(case.api, "_write_cache", fail_cache_write)
    for _ in range(2):
        with pytest.raises(case.api.BrokerError):
            complete(case)
    row, = book_state(case, requests=49, tokens=53882, reserved=False)
    assert (row["status"], row["reconciliation_status"], row["tokens"]) == ("FAILED", "SETTLED", 12)
    assert (row["input_tokens"], row["output_tokens"]) == (10, 2)
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases
