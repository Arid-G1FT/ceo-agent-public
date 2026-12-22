"""Strict container Broker mailbox tests with synthetic tmpfs paths."""

from hashlib import sha256
import json
import os
from uuid import UUID, uuid5

import pytest


ATTEMPT = "ec00a7e7-bd6a-43c9-a97d-1d4e00d0b785"
RUN = "84e03d96-a603-4eff-83b3-ab25962be5e2"
OTHER_RUN = "4a6ada74-dfd9-4c13-885b-2efbea6e4f13"
PROMPT = "Summarize the approved synthetic note."
PROMPT_HASH = sha256(PROMPT.encode("utf-8")).hexdigest()
MESSAGE_ID = str(uuid5(UUID(ATTEMPT), "deepseek-v4-pro"))
REQUEST_ID = str(uuid5(UUID(RUN), "deerflow-provider-broker-turn-1"))
REQUEST_FILE = "provider-request.json"
RESPONSE_FILE = "provider-response.json"
REQUEST = {"run_id": RUN, "request_id": REQUEST_ID, "prompt_sha256": PROMPT_HASH}
USER = {"role": "user", "id": MESSAGE_ID, "content": PROMPT}
SYSTEM = {"role": "system", "id": None, "content": "Ignored framework-only instructions."}
BODY = b'{"result":"synthetic response payload"}'


@pytest.fixture
def mailbox():
    # The red run can collect every test before the production module exists.
    from adapters.executors.deerflow import container_broker
    return container_broker


def test_initial_task_validation_accepts_gateway_injected_id(mailbox):
    injected = {**USER, "id": MESSAGE_ID + "__user"}
    for messages in ([USER], [SYSTEM, SYSTEM, injected]):
        assert mailbox.validate_model_input(messages, attempt_id=ATTEMPT, prompt_sha256=PROMPT_HASH) is None
    assert mailbox.make_request(RUN, PROMPT_HASH) == REQUEST


def test_model_input_rejects_changed_task_history_tools_and_late_system_message(mailbox):
    for messages in (
        [], [SYSTEM], [USER, USER], [USER, SYSTEM],
        [{**USER, "id": OTHER_RUN}], [{**USER, "id": MESSAGE_ID + "__user__user"}],
        [{**USER, "content": PROMPT + " "}], [{**USER, "content": [{"type": "text", "text": PROMPT}]}],
        [{**USER, "tool_calls": []}], [USER, {"role": "assistant", "id": None, "content": "history"}],
        [{"role": "tool", "id": None, "content": "history"}, USER],
    ):
        with pytest.raises(mailbox.MailboxError):
            mailbox.validate_model_input(messages, attempt_id=ATTEMPT, prompt_sha256=PROMPT_HASH)


def test_model_input_limits_each_prompt_and_the_full_message_projection(mailbox):
    too_long = "界" * 2731
    with pytest.raises(mailbox.MailboxError):
        mailbox.validate_model_input([{**USER, "content": too_long}], attempt_id=ATTEMPT,
                                     prompt_sha256=sha256(too_long.encode("utf-8")).hexdigest())
    with pytest.raises(mailbox.MailboxError):
        mailbox.validate_model_input([{**SYSTEM, "content": "x" * (96 * 1024)}, USER],
                                     attempt_id=ATTEMPT, prompt_sha256=PROMPT_HASH)


def test_request_validates_canonical_ids_fixed_turn_and_bootstrap_hash(mailbox, tmp_path):
    for changed in ({"run_id": RUN.upper()}, {"request_id": OTHER_RUN}, {"prompt_sha256": "0" * 64},
                    {"prompt_sha256": PROMPT_HASH.upper()}, {"model": "alternate"}, {"body": PROMPT}):
        with pytest.raises(mailbox.MailboxError):
            mailbox.publish_request(tmp_path, REQUEST | changed, prompt_sha256=PROMPT_HASH)
    assert not (tmp_path / REQUEST_FILE).exists()


def test_exact_replay_keeps_one_request_and_rejects_a_different_run(mailbox, tmp_path):
    assert mailbox.pull_request(tmp_path, prompt_sha256=PROMPT_HASH) is None
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    path = tmp_path / REQUEST_FILE
    first = path.stat()
    assert json.loads(path.read_bytes()) == REQUEST
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    later = path.stat()
    assert (first.st_ino, first.st_mtime_ns) == (later.st_ino, later.st_mtime_ns)
    with pytest.raises(mailbox.MailboxError):
        mailbox.publish_request(tmp_path, mailbox.make_request(OTHER_RUN, PROMPT_HASH), prompt_sha256=PROMPT_HASH)
    assert mailbox.pull_request(tmp_path, prompt_sha256=PROMPT_HASH) == REQUEST


def test_response_is_bound_to_request_and_exact_replay_does_not_overwrite(mailbox, tmp_path):
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    assert mailbox.read_response(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH) is None
    response = mailbox.make_response(REQUEST, BODY)
    assert set(response) == {*REQUEST, "status", "body_sha256", "body_base64"}
    assert response["status"] == "OK" and response["body_sha256"] == sha256(BODY).hexdigest()
    mailbox.push_response(tmp_path, response, prompt_sha256=PROMPT_HASH)
    path = tmp_path / RESPONSE_FILE
    first = path.stat()
    mailbox.push_response(tmp_path, response, prompt_sha256=PROMPT_HASH)
    later = path.stat()
    assert (first.st_ino, first.st_mtime_ns) == (later.st_ino, later.st_mtime_ns)
    with pytest.raises(mailbox.MailboxError):
        mailbox.push_response(tmp_path, mailbox.make_response(REQUEST, b"different"), prompt_sha256=PROMPT_HASH)
    assert mailbox.read_response(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH) == BODY


def test_response_rejects_unbound_wrong_request_tampering_and_extra_fields(mailbox, tmp_path):
    response = mailbox.make_response(REQUEST, BODY)
    with pytest.raises(mailbox.MailboxError):
        mailbox.push_response(tmp_path, response, prompt_sha256=PROMPT_HASH)
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    other = mailbox.make_request(OTHER_RUN, PROMPT_HASH)
    for invalid in (mailbox.make_response(other, BODY), response | {"body_sha256": "0" * 64},
                    response | {"body_base64": "invalid*"}, response | {"headers": {}}):
        with pytest.raises(mailbox.MailboxError):
            mailbox.push_response(tmp_path, invalid, prompt_sha256=PROMPT_HASH)
    assert not (tmp_path / RESPONSE_FILE).exists()


def test_fixed_failure_envelope_has_no_payload_and_cannot_be_replaced(mailbox, tmp_path):
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    response = mailbox.make_response(REQUEST, None)
    assert response == REQUEST | {"status": "FAILED"}
    with pytest.raises(mailbox.MailboxError):
        mailbox.push_response(tmp_path, response | {"error": "untrusted exception"}, prompt_sha256=PROMPT_HASH)
    mailbox.push_response(tmp_path, response, prompt_sha256=PROMPT_HASH)
    with pytest.raises(mailbox.MailboxError):
        mailbox.read_response(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    with pytest.raises(mailbox.MailboxError):
        mailbox.push_response(tmp_path, mailbox.make_response(REQUEST, BODY), prompt_sha256=PROMPT_HASH)


def test_decode_rejects_duplicate_nonfinite_nonobject_and_oversized_json(mailbox):
    for raw in (b'{"v": 1, "v": 2}', b'{"v": NaN}', b'{"v": Infinity}', b'{"v": 1e99999}',
                b'{"v": -Infinity}', b"[]", b"\xff", b"{}" + b" " * (96 * 1024)):
        with pytest.raises(mailbox.MailboxError):
            mailbox.decode_envelope(raw)
    assert mailbox.decode_envelope(b'{"request":null}') == {"request": None}


def test_response_is_bounded_at_64_kib_before_envelope_encoding(mailbox, tmp_path):
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    max_body = b"x" * (64 * 1024)
    with pytest.raises(mailbox.MailboxError):
        mailbox.make_response(REQUEST, max_body + b"x")
    mailbox.push_response(tmp_path, mailbox.make_response(REQUEST, max_body), prompt_sha256=PROMPT_HASH)
    assert mailbox.read_response(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH) == max_body


def test_persisted_request_rejects_link_and_wrong_bootstrap_hash(mailbox, tmp_path):
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    path = tmp_path / REQUEST_FILE
    with pytest.raises(mailbox.MailboxError):
        mailbox.pull_request(tmp_path, prompt_sha256="0" * 64)
    alias = tmp_path / "second-name.json"
    os.link(path, alias)
    with pytest.raises(mailbox.MailboxError):
        mailbox.pull_request(tmp_path, prompt_sha256=PROMPT_HASH)
    assert path.read_bytes() == alias.read_bytes()


def test_corrupt_cached_response_is_not_read_or_replaced(mailbox, tmp_path):
    mailbox.publish_request(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    path = tmp_path / RESPONSE_FILE
    invalid = b'{"status":"OK","status":"FAILED"}'
    path.write_bytes(invalid)
    with pytest.raises(mailbox.MailboxError):
        mailbox.read_response(tmp_path, REQUEST, prompt_sha256=PROMPT_HASH)
    with pytest.raises(mailbox.MailboxError):
        mailbox.push_response(tmp_path, mailbox.make_response(REQUEST, BODY), prompt_sha256=PROMPT_HASH)
    assert path.read_bytes() == invalid


def test_report_mailbox_separates_slots_and_replays_exactly(mailbox, tmp_path):
    first = mailbox.make_report_request(RUN, PROMPT_HASH, slot=1, purpose="lead")
    second = mailbox.make_report_request(RUN, PROMPT_HASH, slot=2, purpose="summary",
                                         previous_delivery_sha256=sha256(BODY).hexdigest())
    assert mailbox.pull_report_request(tmp_path, run_id=RUN, prompt_sha256=PROMPT_HASH) is None
    with pytest.raises(mailbox.MailboxError):
        mailbox.publish_report_request(tmp_path, second, run_id=RUN, prompt_sha256=PROMPT_HASH)
    mailbox.publish_report_request(tmp_path, first, run_id=RUN, prompt_sha256=PROMPT_HASH)
    assert mailbox.pull_report_request(tmp_path, run_id=RUN, prompt_sha256=PROMPT_HASH) == first
    response = mailbox.make_report_response(first, BODY)
    mailbox.push_report_response(tmp_path, response, run_id=RUN, prompt_sha256=PROMPT_HASH)
    mailbox.push_report_response(tmp_path, response, run_id=RUN, prompt_sha256=PROMPT_HASH)
    assert mailbox.read_report_response(tmp_path, first, run_id=RUN, prompt_sha256=PROMPT_HASH) == BODY
    assert mailbox.pull_report_request(tmp_path, run_id=RUN, prompt_sha256=PROMPT_HASH) is None
    mailbox.publish_report_request(tmp_path, second, run_id=RUN, prompt_sha256=PROMPT_HASH)
    assert mailbox.pull_report_request(tmp_path, run_id=RUN, prompt_sha256=PROMPT_HASH) == second
    assert mailbox.pull_request(tmp_path, prompt_sha256=PROMPT_HASH) is None


def test_report_mailbox_rejects_unbound_payload_and_previous_delivery_drift(mailbox, tmp_path):
    first = mailbox.make_report_request(RUN, PROMPT_HASH, slot=1, purpose="lead")
    for entry in (first | {"body": "synthetic irrelevant input"}, first | {"run_id": OTHER_RUN}):
        with pytest.raises(mailbox.MailboxError):
            mailbox.publish_report_request(tmp_path, entry, run_id=RUN, prompt_sha256=PROMPT_HASH)
    mailbox.publish_report_request(tmp_path, first, run_id=RUN, prompt_sha256=PROMPT_HASH)
    mailbox.push_report_response(tmp_path, mailbox.make_report_response(first, BODY),
                                 run_id=RUN, prompt_sha256=PROMPT_HASH)
    second = mailbox.make_report_request(RUN, PROMPT_HASH, slot=2, purpose="lead",
                                         previous_delivery_sha256="a" * 64)
    with pytest.raises(mailbox.MailboxError):
        mailbox.publish_report_request(tmp_path, second, run_id=RUN, prompt_sha256=PROMPT_HASH)
    for slot in (True, 0, 7):
        with pytest.raises(mailbox.MailboxError):
            mailbox.make_report_request(RUN, PROMPT_HASH, slot=slot, purpose="lead")



def test_report_native_retry_reuses_already_delivered_slot(mailbox, tmp_path):
    work = {"run_id": RUN, "prompt_sha256": PROMPT_HASH}
    call = sha256(b"native checkpoint, task and purpose").hexdigest()
    other_call = sha256(b"next native task").hexdigest()
    def bind(key, purpose="lead"):
        return mailbox.bind_report_invocation(tmp_path, **work, invocation_sha256=key, purpose=purpose)
    first = bind(call)
    assert bind(call) == first
    with pytest.raises(mailbox.MailboxError):
        bind(other_call)
    mailbox.push_report_response(tmp_path, mailbox.make_report_response(first, BODY), **work)
    assert bind(call) == first
    assert mailbox.pull_report_request(tmp_path, **work) is None
    assert mailbox.read_report_response(tmp_path, first, **work) == BODY
    second = bind(other_call, "summary")
    assert second["slot"] == 2 and second["previous_delivery_sha256"] == sha256(BODY).hexdigest()
    with pytest.raises(mailbox.MailboxError):
        bind(other_call, "lead")


def test_report_native_retry_recovers_interrupted_request_publication(mailbox, tmp_path, monkeypatch):
    work = {"run_id": RUN, "prompt_sha256": PROMPT_HASH}
    call = sha256(b"stable invocation after restart").hexdigest()
    def bind():
        return mailbox.bind_report_invocation(tmp_path, **work, invocation_sha256=call, purpose="lead")
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise mailbox.MailboxError("simulated interruption after slot record")
        patch.setattr(mailbox, "publish_report_request", interrupted)
        with pytest.raises(mailbox.MailboxError):
            bind()
    assert mailbox.pull_report_request(tmp_path, **work) is None
    first = bind()
    assert first["slot"] == 1
    assert mailbox.pull_report_request(tmp_path, **work) == first



def test_replacement_mailbox_consumes_global_prefix_without_replaying_it(mailbox, tmp_path):
    prompt = {"run_id": OTHER_RUN, "prompt_sha256": PROMPT_HASH}
    previous = sha256(b"completed old response").hexdigest()
    proof = {"parent_run_id": RUN, "prompt_sha256": PROMPT_HASH, "slots": 2,
             "previous_delivery_sha256": previous, "summary": True, "source_seal_sha256": "d"*64}
    mailbox.install_report_prefix(tmp_path, proof)
    mailbox.install_report_prefix(tmp_path, proof)
    with pytest.raises(mailbox.MailboxError):
        mailbox.install_report_prefix(tmp_path, {**proof, "previous_delivery_sha256": "f"*64})
    with pytest.raises(mailbox.MailboxError):
        mailbox.pull_report_request(tmp_path, run_id=RUN, prompt_sha256=PROMPT_HASH)
    with pytest.raises(mailbox.MailboxError):
        mailbox.bind_report_invocation(tmp_path, **prompt, purpose="summary", invocation_sha256="1"*64)
    first_new = mailbox.bind_report_invocation(tmp_path, **prompt, purpose="lead", invocation_sha256="3"*64)
    assert first_new["slot"] == 3 and first_new["previous_delivery_sha256"] == previous
    assert mailbox.pull_report_request(tmp_path, **prompt) == first_new
    mailbox.push_report_response(tmp_path, mailbox.make_report_response(first_new, BODY), **prompt)
    assert mailbox.read_report_response(tmp_path, first_new, **prompt) == BODY
    assert mailbox.bind_report_invocation(tmp_path, **prompt, purpose="lead", invocation_sha256="3"*64) == first_new
    assert not (tmp_path / "report-request-1.json").exists()
    assert not (tmp_path / "report-request-2.json").exists()
    for slot in range(4, 7):
        request = mailbox.bind_report_invocation(tmp_path, **prompt, purpose="lead", invocation_sha256=str(slot)*64)
        assert request["slot"] == slot
        mailbox.push_report_response(tmp_path, mailbox.make_report_response(request, BODY), **prompt)
    with pytest.raises(mailbox.MailboxError):
        mailbox.bind_report_invocation(tmp_path, **prompt, purpose="lead", invocation_sha256="7"*64)
