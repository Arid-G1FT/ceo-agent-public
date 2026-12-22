"""Windows Host report Broker: deterministic offline tests with two fake books."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from adapters.executors.kimi_code import provider
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt, freeze_execution_manifest
from packages.contracts.deerflow_report import (
    build_report_request, report_policy, report_policy_sha256, report_turn_digest, verify_report_tools,
)
from packages.contracts.v2 import WorkOrder
from tests.test_deerflow_provider_broker import REQUEST, SyntheticSender, book_state, case, history, reply
from tests.test_deerflow_report_contract import FILES, write_turn
from tests.test_deerflow_report_response import response


@pytest.fixture
def report_case(case):
    order = case.order.model_dump(mode="json")
    task = order["task_input"]
    task["deerflow_output_files"] = list(FILES)
    pin = task["deerflow_execution_manifest"]
    new_pin = freeze_execution_manifest({**pin["snapshot"], "egress_policy_sha256": report_policy_sha256()})
    task["deerflow_execution_manifest"] = new_pin
    snapshot = {**task["deerflow_context"]["snapshot"], "execution_manifest_sha256": new_pin["sha256"],
                "output_policy": FILES}
    task["deerflow_context"] = {"snapshot": snapshot, "sha256": digest(canonical(snapshot))}
    case.order = WorkOrder.model_validate(order)
    attempt = case.kernel.attempt
    container = attempt["deerflow_container"]
    container.update(execution_manifest_sha256=new_pin["sha256"], context_manifest_sha256=task["deerflow_context"]["sha256"])
    prompt = dispatch_prompt(task, attempt["deerflow_grant_id"])
    case.prompt_hash = digest(prompt)
    case.body = build_report_request(prompt, FILES, [])
    case.sender = SyntheticSender(case.api)
    message, observation = write_turn()
    case.sender.body = canonical(response(message, finish="tool_calls")).encode()
    case.observation = observation
    case.requests = []
    case.slots = []
    case.attempt = attempt

    def post(path, *, json, follow_redirects=False):
        assert path == case.kernel.path + "/deerflow-container/inference-authorize"
        assert not follow_redirects
        case.requests.append(deepcopy(json))
        phase = json["phase"]
        preflight = json.get("preflight", False)
        assert type(preflight) is bool and (not preflight or phase == "send")
        slot = json["slot"]
        wanted = {key: json[key] for key in ("slot", "purpose", "previous_delivery_sha256", "request_id",
                                            "run_id", "body_sha256", "turn_digest", "container_id", "instance_id")}
        wanted.update(attempt_id=case.order.attempt_id, grant_id=attempt["deerflow_grant_id"],
                      egress_policy_sha256=report_policy_sha256())
        assert wanted["turn_digest"] == report_turn_digest(
            wanted["attempt_id"], wanted["run_id"], slot, wanted["purpose"],
            wanted["body_sha256"], wanted["previous_delivery_sha256"])
        if slot > len(case.slots):
            assert phase == "send" and slot == len(case.slots) + 1
            entry = dict(wanted, delivery_sha256=None)
            if not preflight:
                case.slots.append(entry)
        else:
            entry = case.slots[slot - 1]
            assert all(entry[key] == value for key, value in wanted.items())
        if phase == "deliver":
            assert entry["delivery_sha256"] in (None, json["delivery_sha256"])
            entry["delivery_sha256"] = json["delivery_sha256"]
        attempt["deerflow_report_slots"] = deepcopy(case.slots)
        return reply(200, {**{key: report_policy()[key] for key in ("provider", "model", "endpoint")},
            "decision": "CHECKED" if preflight else "ALLOW", **{key: entry[key] for key in ("attempt_id", "grant_id", "run_id",
            "request_id", "slot", "purpose", "previous_delivery_sha256", "delivery_sha256", "egress_policy_sha256")}})
    case.kernel.post = post
    return case


def broker(case, observer=None):
    from adapters.executors.deerflow.report_broker import HostReportBroker
    return HostReportBroker(case.kernel, case.order, case.runtime, case.sender, observe_tool=observer)


def turn(case, *, broker_instance=None, request=REQUEST, slot=1, purpose="lead"):
    return (broker_instance or broker(case)).complete_report(
        case.run, request, case.prompt_hash, slot=slot, purpose=purpose)


def test_report_persists_one_delivery_and_replays_without_resending(report_case):
    case = report_case
    result = turn(case)
    assert sha256(result).hexdigest() == case.slots[0]["delivery_sha256"]
    assert json.loads(result)["choices"][0]["message"]["tool_calls"][0]["id"] == "call_1"
    assert turn(case) == result
    assert len(case.sender.requests) == 1
    sent_body, _, _ = case.sender.requests[0]
    assert sent_body == case.body and json.loads(sent_body)["max_tokens"] == 2048
    assert [request["phase"] for request in case.requests] == ["send", "send", "deliver", "deliver"]
    assert [r.get("preflight", False) for r in case.requests] == [True, False, False, False]
    record, = book_state(case, requests=49, tokens=53887, reserved=False)
    assert record["reserved_tokens"] >= len(case.body) + 2048
    assert record["reconciliation_status"] == "SETTLED"


@pytest.mark.parametrize("missing", ["cache", "ledger"])
def test_delivered_slot_without_its_local_proof_never_sends(report_case, missing):
    case = report_case
    turn(case)
    if missing == "cache":
        (case.runtime.directory / "report-broker" / f"{REQUEST}.json").unlink()
    else:
        book = provider.load_ledger()
        book["records"] = []
        provider.save_ledger(book)
    before = provider.load_ledger()
    with pytest.raises(case.api.BrokerError):
        turn(case)
    assert provider.load_ledger() == before and len(case.sender.requests) == 1


def test_unknown_send_cannot_be_repeated_or_rebound(report_case):
    case = report_case
    case.sender.body = RuntimeError("Synthetic transport lost its outcome")
    with pytest.raises(case.api.BrokerError):
        turn(case)
    for request in (REQUEST, str(uuid4())):
        with pytest.raises(case.api.BrokerError):
            turn(case, request=request)
    assert len(case.sender.requests) == 1
    record, = book_state(case, requests=49, tokens=53870, reserved=True)
    assert record["reconciliation_status"] == "PENDING"


def test_continuation_requires_independently_observed_tool_then_rebuilds_request(report_case):
    case = report_case
    turn(case)
    case.sender.body = canonical(response(write_turn("sales.csv", "region,units\nSouth,17\n", "call_2")[0],
                                          finish="tool_calls")).encode()
    with pytest.raises(case.api.BrokerError):
        turn(case, request=str(uuid4()), slot=2)
    assert len(case.sender.requests) == 1
    def observe(source, assistant):
        assert source == case.slots[0] and assistant["tool_calls"][0]["id"] == "call_1"
        return case.observation
    result = turn(case, broker_instance=broker(case, observe), request=str(uuid4()), slot=2)
    assert json.loads(result)["choices"][0]["message"]["tool_calls"][0]["id"] == "call_2"
    body = json.loads(case.sender.requests[1][0])
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "tool"]
    assert len(case.slots) == 2
    assert case.slots[1]["previous_delivery_sha256"] == case.slots[0]["delivery_sha256"]



def test_bound_unconfirmed_slot_without_a_host_receipt_fails_closed(report_case):
    case = report_case
    case.sender.body = RuntimeError("Synthetic transport lost its outcome")
    with pytest.raises(case.api.BrokerError):
        turn(case)
    book = provider.load_ledger()
    book.update(records=[], reserved_tokens=0)
    provider.save_ledger(book)
    before = provider.load_ledger()
    with pytest.raises(case.api.BrokerError):
        turn(case)
    assert provider.load_ledger() == before
    assert len(case.sender.requests) == 1


def test_checkpoint_source_uses_original_native_witness_and_read_only_settlement(report_case, monkeypatch):
    case = report_case
    turn(case)
    case.attempt.update(deerflow_gateway_status="waiting_for_input", deerflow_terminal_event_seen=True)
    before = provider.load_ledger()
    calls_before = list(case.sender.requests)
    monkeypatch.setattr(provider, "settle", lambda *a, **k: pytest.fail("Source proof must not settle"))
    with pytest.raises(case.api.BrokerError):
        broker(case).checkpoint_source(case.run, case.prompt_hash)
    observed = broker(case, lambda source, message: case.observation)
    proof = observed.checkpoint_source(case.run, case.prompt_hash)
    assert proof == {"slots": [{"request_id": REQUEST, "delivery_sha256": case.slots[0]["delivery_sha256"],
                 "host_receipt_sha256": digest(canonical(provider.project_broker_record(REQUEST))),
                 "tool_observation_sha256": verify_report_tools(write_turn()[0], FILES, case.observation)["sha256"]}],
                 "files": {key: sha256(data).hexdigest() for key, data in case.observation[0]["files"].items()}}
    assert provider.load_ledger() == before and case.sender.requests == calls_before
    case.attempt["deerflow_terminal_event_seen"] = False
    with pytest.raises(case.api.BrokerError):
        observed.checkpoint_source(case.run, case.prompt_hash)


def test_reports_two_writes_one_summary_presentation_and_final_with_no_extra_send(report_case):
    case = report_case
    first, first_observed = write_turn()
    second, second_observed = write_turn("sales.csv", "region,units\nSouth,17\n", "call_2")
    present = {"role": "assistant", "content": "", "tool_calls": [{"id": "call_3", "type": "function",
        "function": {"name": "present_files", "arguments": json.dumps({"filepaths": sorted(FILES)})}}]}
    contents = {key: raw for row in [*first_observed, *second_observed] for key, raw in row["files"].items()}
    observed = {"call_1": first_observed, "call_2": second_observed, "call_3": [{
        "call_id": "call_3", "name": "present_files",
        "result": {"files": [first_observed[0]["result"], second_observed[0]["result"]]}, "files": contents,
    }]}
    calls = [("lead", response(first, finish="tool_calls")),
             ("summary", response()),
             ("lead", response(second, finish="tool_calls")),
             ("lead", response(present, finish="tool_calls")),
             ("lead", response())]
    worker = broker(case, lambda source, msg: observed[msg["tool_calls"][0]["id"]])
    for index, (purpose, payload) in enumerate(calls, 1):
        case.sender.body = canonical(payload).encode()
        request_id = str(uuid4())
        result = turn(case, broker_instance=worker, request=request_id, slot=index, purpose=purpose)
        assert turn(case, broker_instance=worker, request=request_id, slot=index, purpose=purpose) == result
        assert len(case.sender.requests) == index
    with pytest.raises(case.api.BrokerError):
        turn(case, broker_instance=worker, request=str(uuid4()), slot=6)
    assert len(case.sender.requests) == 5
    book_state(case, requests=53, tokens=53955, reserved=False)



def test_host_pumps_two_mailbox_slots_through_the_same_isolated_books(report_case, tmp_path):
    from adapters.executors.deerflow import container_broker as mailbox

    case = report_case
    work = tmp_path / "mailbox"
    work.mkdir()
    binding = {"run_id": case.run, "prompt_sha256": case.prompt_hash}
    bridge = SimpleNamespace(pull=lambda: mailbox.pull_report_request(work, **binding),
                             push=lambda value: mailbox.push_report_response(work, value, **binding))
    worker = broker(case, lambda source, msg: case.observation)
    assert not worker.pump_report_once(bridge, **binding)
    first = mailbox.make_report_request(case.run, case.prompt_hash, slot=1, purpose="lead")
    mailbox.publish_report_request(work, first, **binding)
    assert worker.pump_report_once(bridge, **binding)
    assert not worker.pump_report_once(bridge, **binding)
    previous = sha256(mailbox.read_report_response(work, first, **binding)).hexdigest()
    second = mailbox.make_report_request(case.run, case.prompt_hash, slot=2, purpose="summary",
                                          previous_delivery_sha256=previous)
    mailbox.publish_report_request(work, second, **binding)
    case.sender.body = canonical(response()).encode()
    assert worker.pump_report_once(bridge, **binding)
    assert not worker.pump_report_once(bridge, **binding)
    assert json.loads(mailbox.read_report_response(work, second, **binding))["choices"][0]["message"]["content"]
    assert len(case.sender.requests) == 2
    book_state(case, requests=50, tokens=53904, reserved=False)


def test_host_rejects_mailbox_previous_hash_before_reserving(report_case):
    from adapters.executors.deerflow import container_broker as mailbox

    case = report_case
    turn(case)
    worker = broker(case, lambda source, msg: case.observation)
    request = mailbox.make_report_request(case.run, case.prompt_hash, slot=2, purpose="lead",
                                          previous_delivery_sha256="f" * 64)
    before = provider.load_ledger()
    bridge = SimpleNamespace(pull=lambda: request, push=lambda _: pytest.fail("unexpected publish"))
    with pytest.raises(case.api.BrokerError):
        worker.pump_report_once(bridge, run_id=case.run, prompt_sha256=case.prompt_hash)
    assert len(case.sender.requests) == 1
    assert provider.load_ledger() == before



def test_host_recovers_lost_mailbox_publication_without_second_settlement(report_case, tmp_path):
    from adapters.executors.deerflow import container_broker as mailbox

    case = report_case
    work = tmp_path / "mailbox"
    work.mkdir()
    binding = {"run_id": case.run, "prompt_sha256": case.prompt_hash}
    first = mailbox.make_report_request(case.run, case.prompt_hash, slot=1, purpose="lead")
    mailbox.publish_report_request(work, first, **binding)

    def unavailable(_):
        raise OSError("synthetic interruption after Host delivery authorization")
    bridge = SimpleNamespace(pull=lambda: mailbox.pull_report_request(work, **binding), push=unavailable)
    with pytest.raises(case.api.BrokerError):
        broker(case).pump_report_once(bridge, **binding)
    assert mailbox.read_report_response(work, first, **binding) is None
    assert case.slots[0]["delivery_sha256"]
    receipt, = book_state(case, requests=49, tokens=53887, reserved=False)
    assert receipt["reconciliation_status"] == "SETTLED"
    before = provider.load_ledger()
    bridge.push = lambda value: mailbox.push_report_response(work, value, **binding)
    assert broker(case).pump_report_once(bridge, **binding)
    raw = mailbox.read_report_response(work, first, **binding)
    assert sha256(raw).hexdigest() == case.slots[0]["delivery_sha256"]
    assert len(case.sender.requests) == 1
    assert provider.load_ledger() == before
    assert case.history.read_bytes() == case.history_bytes



def test_report_container_adapter_matches_receipt_then_independently_reads_bounded_bytes(report_case, tmp_path):
    from adapters.executors.deerflow.report_broker import ContainerReportMailbox
    from adapters.executors.deerflow.container_broker import make_report_request
    from types import SimpleNamespace

    case = report_case
    first_body = turn(case)
    source = case.slots[0]
    msg = json.loads(first_body)["choices"][0]["message"]
    native, = case.observation
    receipt = {key: source[key] for key in ("attempt_id", "run_id", "request_id")}
    receipt.update(response_sha256=source["delivery_sha256"],
                   **{key: native[key] for key in ("call_id", "name", "result")})
    runtime = case.runtime
    request = make_report_request(case.run, case.prompt_hash, slot=1, purpose="lead")
    captured = []
    runtime.pull_report_provider_request = lambda container, run: request
    runtime.push_report_provider_response = lambda container, run, env: captured.append(env)
    runtime.read_report_tool_receipt = lambda container, run, call: receipt

    def read(method, path, *, byte_limit):
        assert method == "GET" and byte_limit == FILES["brief.md"]["max_bytes"]
        assert path == f"/api/threads/{case.order.attempt_id}/artifacts/mnt/user-data/outputs/brief.md?download=true"
        return native["files"]["brief.md"]
    wrapped = ContainerReportMailbox(runtime, runtime.container_id, case.run, FILES,
                                    threads=SimpleNamespace(_request=read))
    assert wrapped.pull() == request
    wrapped.push({"synthetic": True})
    assert captured == [{"synthetic": True}]
    assert wrapped.observe(source, msg) == [native]
    receipt["response_sha256"] = "f" * 64
    with pytest.raises(case.api.BrokerError):
        wrapped.observe(source, msg)



def test_report_new_run_without_source_proof_does_not_replay_provider(report_case):
    case = report_case
    original = turn(case)
    assert sha256(original).hexdigest() == case.slots[0]["delivery_sha256"]
    new_run = str(uuid4())
    assert new_run != case.run
    case.run = case.attempt["deerflow_run_id"] = new_run
    before = provider.load_ledger()
    with pytest.raises(case.api.BrokerError):
        turn(case, broker_instance=broker(case, lambda *_: pytest.fail("source was not verified")),
             request=str(uuid4()), slot=2)
    assert len(case.sender.requests) == 1
    assert len(case.slots) == 1 and provider.load_ledger() == before



@pytest.mark.parametrize("damaged", [None, "artifact", "receipt", "observation", "seal"])
def test_restored_report_source_is_read_only_and_next_slot_uses_original_budget(report_case, damaged):
    from dataclasses import replace
    from adapters.executors.deerflow.report_broker import HostReportBroker

    case = report_case
    turn(case)
    case.attempt.update(deerflow_gateway_status="waiting_for_input", deerflow_terminal_event_seen=True)
    proof = broker(case, lambda *_: case.observation).checkpoint_source(case.run, case.prompt_hash)
    if damaged == "receipt":
        proof["slots"][0]["host_receipt_sha256"] = "f"*64
    elif damaged == "observation":
        proof["slots"][0]["tool_observation_sha256"] = "f"*64
    files = dict(case.observation[0]["files"])
    if damaged == "artifact":
        files["brief.md"] = b"damaged synthetic bytes"
    source = {key: case.attempt["deerflow_container"][key] for key in ("profile_sha256", "instance_id", "container_id")}
    directory = case.runtime.directory / "replacement"
    directory.mkdir()
    case.runtime = type(case.runtime)(directory, replace(case.runtime.profile, instance_id=str(uuid4())))
    case.runtime.container_id = "b"*64
    from adapters.executors.deerflow.container_runtime import ContainerRuntime
    target_hash = ContainerRuntime._profile_digest(case.runtime.profile)
    case.attempt["deerflow_container"].update(instance_id=case.runtime.profile.instance_id,
                         container_id=case.runtime.container_id, profile_sha256=target_hash)
    old_run = case.run
    case.run = case.attempt["deerflow_current_run_id"] = str(uuid4())
    checkpoint = {"state": "RESTORED", "source": source, "parent_run_id": old_run,
                  "checkpoint_id": str(uuid4()), "interrupt_id": "a"*32, "journal_high_water": 5,
                  "target_instance_id": case.runtime.profile.instance_id, "target_profile_sha256": target_hash,
                  "snapshot_sha256": "1"*64, "snapshot_bytes": 20, "report_source": proof,
                  "replacement_proof": {"target_container_id": case.runtime.container_id}}
    from packages.contracts.deerflow_report import report_source_seal
    checkpoint["report_source_seal_sha256"] = report_source_seal(
        case.order.attempt_id, case.attempt["deerflow_grant_id"], case.attempt["dedicated_deadline"]["deadline_at"], checkpoint)
    if damaged == "seal":
        checkpoint["journal_high_water"] += 1
    case.attempt["deerflow_checkpoint"] = checkpoint
    case.attempt["deerflow_continuations"] = [{**{key: checkpoint[key] for key in (
        "parent_run_id", "checkpoint_id", "interrupt_id")}, "run_id": case.run}]
    case.sender.body = canonical(response(write_turn("sales.csv", "region,units\nSouth,17\n", "call_2")[0],
                                          finish="tool_calls")).encode()
    def restore(name, maximum):
        assert maximum == FILES[name]["max_bytes"]
        return files[name]
    worker = HostReportBroker(case.kernel, case.order, case.runtime, case.sender, read_restored_file=restore,
        observe_tool=lambda *_: pytest.fail("Must not request an old native receipt from the replacement"))
    before = provider.load_ledger()
    if damaged:
        with pytest.raises(case.api.BrokerError):
            turn(case, broker_instance=worker, request=str(uuid4()), slot=2)
        assert provider.load_ledger() == before and len(case.sender.requests) == 1
    else:
        result = turn(case, broker_instance=worker, request=str(uuid4()), slot=2)
        assert json.loads(result)["choices"][0]["message"]["tool_calls"][0]["id"] == "call_2"
        assert provider.load_ledger()["records"][0] == before["records"][0]
        assert len(case.sender.requests) == 2 and [row["run_id"] for row in case.slots] == [old_run, case.run]
    assert case.history.read_bytes() == case.history_bytes
