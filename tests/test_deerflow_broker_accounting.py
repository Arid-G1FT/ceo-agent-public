"""Exercise Broker accounting against two synthetic project books."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from uuid import uuid4

import pytest

from adapters.executors.kimi_code import provider


ATTEMPT = "ec00a7e7-bd6a-43c9-a97d-1d4e00d0b785"
REQUEST = "84e03d96-a603-4eff-83b3-ab25962be5e2"
BINDING = "a" * 64
BOUND = 100


def write_book(path, **changes):
    book = {"request_count": 0, "total_tokens": 0, "reserved_tokens": 0,
            "cash_cost_cny": 0, "records": []}
    book.update(changes)
    path.write_text(json.dumps(book), encoding="utf-8")


@pytest.fixture
def history(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    main = data / "real-usage-ledger.json"
    history = data / "real-parallel-usage-ledger.json"
    write_book(main, request_count=48, total_tokens=53870)
    write_book(history, request_count=12, total_tokens=13515)
    monkeypatch.setattr(provider, "ROOT", tmp_path)
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(main))
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "80")
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "120000")
    return history


def reserve(**changes):
    arguments = {"attempt_id": ATTEMPT, "request_id": REQUEST,
                 "binding_sha256": BINDING, "required_tokens": BOUND}
    arguments.update(changes)
    return provider.reserve_broker(**arguments)


def race(action):
    barrier = Barrier(2)

    def start():
        barrier.wait(timeout=5)
        return action()

    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = [executor.submit(start) for _ in range(2)]
        return [attempt.result(timeout=10) for attempt in attempts]


def test_concurrent_replay_reserves_once_and_only_one_sender_wins(history):
    first, second = race(reserve)
    assert first == second
    assert first["broker_request_id"] == REQUEST
    assert first["binding_sha256"] == BINDING
    assert first["broker_send_state"] == "RESERVED"
    assert sorted(race(lambda: provider.begin_broker_send(first["receipt_id"], BINDING))) == [False, True]
    book = provider.load_ledger()
    assert (book["request_count"], book["reserved_tokens"], len(book["records"])) == (49, BOUND, 1)
    assert book["records"][0]["broker_send_state"] == "SEND_STARTED"


def test_receipt_and_binding_survive_one_save_before_reservation_returns(history, monkeypatch):
    save = provider.save_ledger

    def interrupt_after_save(book):
        save(book)
        raise RuntimeError("synthetic interruption after committed ledger save")

    with monkeypatch.context() as patch:
        patch.setattr(provider, "save_ledger", interrupt_after_save)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            reserve()
    book = provider.load_ledger()
    assert reserve() == book["records"][0]
    assert (book["request_count"], len(book["records"])) == (49, 1)


@pytest.mark.parametrize("changes", [
    {"attempt_id": "4a6ada74-dfd9-4c13-885b-2efbea6e4f13"},
    {"binding_sha256": "b" * 64},
    {"required_tokens": BOUND + 1},
])
def test_request_key_cannot_be_reused_with_mismatched_fields(history, changes):
    reserve()
    book = provider.load_ledger()
    with pytest.raises(provider.ProviderError) as error:
        reserve(**changes)
    assert error.value.status_code == 409
    assert provider.load_ledger() == book


@pytest.mark.parametrize("changes", [
    {"attempt_id": "invalid"}, {"request_id": REQUEST.upper()},
    {"binding_sha256": "f" * 63}, {"required_tokens": True},
])
def test_requires_canonical_ids_binding_and_positive_integer_bound(history, changes):
    with pytest.raises(ValueError):
        reserve(**changes)
    assert provider.load_ledger()["request_count"] == 48


def test_unknown_usage_is_pending_and_exact_replay_cannot_send(history):
    first = reserve()
    receipt_id = first["receipt_id"]
    assert provider.begin_broker_send(receipt_id, BINDING)
    row = provider.settle(receipt_id, BOUND, tokens=0, usage_status="AUDITED",
                          status="FAILED", process_started=True)
    assert (row["tokens"], row["usage_status"], row["reconciliation_status"]) == (None, "UNAVAILABLE", "PENDING")
    assert reserve() == row
    assert not provider.begin_broker_send(receipt_id, BINDING)
    with pytest.raises(provider.ProviderError) as error:
        reserve(request_id=str(uuid4()))
    assert error.value.status_code == 429
    with pytest.raises(provider.ProviderError) as error:
        provider.settle(receipt_id, BOUND, status="FAILED", process_started=False)
    assert error.value.status_code == 409
    book = provider.load_ledger()
    assert (book["total_tokens"], book["reserved_tokens"], book["request_count"]) == (53870, BOUND, 49)


def test_audited_settlement_and_pre_send_cancellation_close_send_gate(history):
    first = reserve()
    first_id = first["receipt_id"]
    with pytest.raises(provider.ProviderError) as error:
        provider.begin_broker_send(first_id, "b" * 64)
    assert error.value.status_code == 409
    assert provider.begin_broker_send(first_id, BINDING)
    changes = {"tokens": 7, "usage_status": "AUDITED", "status": "SUCCEEDED", "process_started": True,
               "input_tokens": 5, "output_tokens": 2, "http_status": 200, "provider": "deepseek",
               "model": "deepseek-v4-pro", "cash_reconciliation_status": "PROVIDER_STATEMENT_UNVERIFIED"}
    with pytest.raises(ValueError):
        provider.settle(first_id, BOUND, **changes, body="synthetic body")
    settled = provider.settle(first_id, BOUND, **changes)
    assert provider.settle(first_id, BOUND, **changes) == settled
    assert settled["reconciliation_status"] == "SETTLED"
    assert (settled["input_tokens"], settled["output_tokens"], settled["http_status"]) == (5, 2, 200)
    assert not provider.begin_broker_send(first_id, BINDING)

    second_id = reserve(request_id=str(uuid4()))["receipt_id"]
    cancelled = provider.settle(second_id, BOUND, status="FAILED", process_started=False)
    assert (cancelled["tokens"], cancelled["reconciliation_status"]) == (0, "SETTLED")
    assert not provider.begin_broker_send(second_id, BINDING)
    book = provider.load_ledger()
    assert (book["total_tokens"], book["reserved_tokens"], book["request_count"]) == (53877, 0, 50)


@pytest.mark.parametrize("counts", [
    {}, {"input_tokens": 7}, {"output_tokens": 0}, {"input_tokens": 0, "output_tokens": 7},
])
def test_broker_incomplete_usage_keeps_reservation_pending(history, counts):
    receipt = reserve()["receipt_id"]
    assert provider.begin_broker_send(receipt, BINDING)
    pending = provider.settle(receipt, BOUND, tokens=7, usage_status="AUDITED",
                              status="FAILED", process_started=True, **counts)
    assert (pending["tokens"], pending["usage_status"], pending["reconciliation_status"]) == (None, "UNAVAILABLE", "PENDING")
    assert "input_tokens" not in pending and "output_tokens" not in pending
    assert not provider.begin_broker_send(receipt, BINDING)
    book = provider.load_ledger()
    assert (book["total_tokens"], book["reserved_tokens"], book["records"]) == (53870, BOUND, [pending])


@pytest.mark.parametrize("mutation", [
    {"input_tokens": 6, "output_tokens": 1}, {"status": "FAILED"}, {"http_status": 201},
])
def test_broker_settled_replay_requires_identical_payload(history, mutation):
    receipt = reserve()["receipt_id"]
    assert provider.begin_broker_send(receipt, BINDING)
    changes = {"tokens": 7, "input_tokens": 7, "output_tokens": 0, "usage_status": "AUDITED",
               "status": "SUCCEEDED", "process_started": True, "http_status": 200}
    settled = provider.settle(receipt, BOUND, **changes)
    assert settled["reconciliation_status"] == "SETTLED"
    assert provider.settle(receipt, BOUND, **changes) == settled
    book = provider.load_ledger()
    with pytest.raises(provider.ProviderError) as error:
        provider.settle(receipt, BOUND, **(changes | mutation))
    assert error.value.status_code == 409
    assert provider.load_ledger() == book


@pytest.mark.parametrize("changes", [
    {"input_tokens": 3, "output_tokens": 3}, {"input_tokens": True, "output_tokens": 6},
    {"http_status": 601}, {"provider": "synthetic provider"}, {"model": "synthetic model"},
    {"cash_reconciliation_status": "AUDITED"},
])
def test_rejects_invalid_settlement_metadata(history, changes):
    receipt = reserve()["receipt_id"]
    assert provider.begin_broker_send(receipt, BINDING)
    book = provider.load_ledger()
    with pytest.raises(ValueError):
        provider.settle(receipt, BOUND, tokens=7, usage_status="AUDITED", process_started=True, **changes)
    assert provider.load_ledger() == book


@pytest.mark.parametrize("other_book", [
    {"request_count": 32}, {"total_tokens": 66031}, {"reserved_tokens": 1},
    {"records": [{"reconciliation_status": "PENDING"}]},
])
def test_new_request_respects_both_books_and_project_limits(history, monkeypatch, other_book):
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "100")
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "150000")
    write_book(history, **other_book)
    book = provider.load_ledger()
    with pytest.raises(provider.ProviderError) as error:
        reserve()
    assert error.value.status_code == 429
    assert provider.load_ledger() == book


def test_request_key_is_unique_across_both_books(history):
    write_book(history, request_count=1, records=[{"broker_request_id": REQUEST, "attempt_id": str(uuid4())}])
    with pytest.raises(provider.ProviderError) as error:
        reserve()
    assert error.value.status_code == 409
    assert provider.load_ledger()["request_count"] == 48


def test_preexisting_reservation_cannot_send_when_other_book_becomes_pending(history):
    receipt = reserve()
    write_book(history, request_count=1, reserved_tokens=5, records=[{"reconciliation_status": "PENDING"}])
    assert reserve() == receipt
    with pytest.raises(provider.ProviderError) as error:
        provider.begin_broker_send(receipt["receipt_id"], BINDING)
    assert error.value.status_code == 429
    assert provider.load_ledger()["records"] == [receipt]


@pytest.mark.parametrize(("setting", "limit", "exact_limit"), [
    ("CEO_AGENT_MAX_REQUESTS", "60", "61"),
    ("CEO_AGENT_MAX_TOKENS", "67484", "67485"),
])
def test_begin_rechecks_tightened_aggregate_limits(history, monkeypatch, setting, limit, exact_limit):
    receipt = reserve()
    monkeypatch.setenv(setting, limit)
    assert reserve() == receipt
    with pytest.raises(provider.ProviderError) as error:
        provider.begin_broker_send(receipt["receipt_id"], BINDING)
    assert error.value.status_code == 429
    assert provider.load_ledger()["records"] == [receipt]
    monkeypatch.setenv(setting, exact_limit)
    assert provider.begin_broker_send(receipt["receipt_id"], BINDING)


def test_broker_cannot_settle_an_unsent_request_as_succeeded(history):
    receipt = reserve()
    with pytest.raises(ValueError):
        provider.settle(receipt["receipt_id"], BOUND, status="SUCCEEDED", process_started=False)
    book = provider.load_ledger()
    assert (book["reserved_tokens"], book["records"]) == (BOUND, [receipt])
