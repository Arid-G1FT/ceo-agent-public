import hashlib
import json
from copy import deepcopy
from uuid import UUID, uuid5

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
from adapters.executors.deerflow.threads import DeerFlowThreads


ATTEMPT = "a0000000-0000-4000-a000-000000000001"
PARENT = "b0000000-0000-4000-a000-000000000002"
CHECKPOINT = "c0000000-0000-4000-a000-000000000003"
KEY = "d0000000-0000-4000-a000-000000000004"
OTHER = "e0000000-0000-4000-a000-000000000005"
INTERRUPT = "a1" * 16
MODEL = "offline-regional-sales"
PROMPT = "Summarize approved synthetic sales."
REPLY = "使用 North 样例"
THREAD = f"/api/threads/{ATTEMPT}"
RUNS = THREAD + "/runs"
RESUME = {
    "checkpoint_id": CHECKPOINT,
    "command": {"resume": {INTERRUPT: REPLY}},
    "metadata": {
        "ceo_agent_attempt_id": ATTEMPT,
        "ceo_parent_run_id": PARENT,
        "ceo_checkpoint_id": CHECKPOINT,
        "ceo_continuation_key": KEY,
    },
    "config": {"configurable": {"model_name": MODEL}},
}
APPROVAL = {
    "attempt_id": ATTEMPT,
    "parent_run_id": PARENT,
    "checkpoint_id": CHECKPOINT,
    "interrupt_id": INTERRUPT,
    "reply_sha256": hashlib.sha256(REPLY.encode("utf-8")).hexdigest(),
    "model_name": MODEL,
    "key": KEY,
}


def gateway(**options):
    forwarded = []

    async def upstream(scope, receive, send):
        request = Request(scope, receive)
        forwarded.append((request.method, request.url.path, request.headers.get("idempotency-key"),
                          await request.json() if request.method == "POST" else None))
        await JSONResponse({"accepted": True})(scope, receive, send)

    app = single_attempt_app(upstream, ATTEMPT, MODEL, hashlib.sha256(PROMPT.encode()).hexdigest(), **options)
    return TestClient(app), forwarded


def resume_request(client, body=RESUME, key=KEY, path=RUNS):
    return client.post(path, json=body, headers={"Idempotency-Key": key})


async def approve_exact(candidate):
    return candidate == APPROVAL


def initial_request_body():
    return {
        "input": {"messages": [{"id": str(uuid5(UUID(ATTEMPT), MODEL)), "role": "user", "content": PROMPT}]},
        "config": {"configurable": {"model_name": MODEL}},
        "metadata": {"ceo_agent_attempt_id": ATTEMPT},
    }


def test_default_guard_blocks_state_and_resume():
    client, forwarded = gateway()
    assert client.get(THREAD + "/state").status_code == 403
    assert resume_request(client).status_code == 403
    assert forwarded == []


def test_enabled_guard_only_opens_state_read_for_its_attempt():
    client, forwarded = gateway(continuation_authorizer=approve_exact)
    assert client.get(THREAD + "/state").status_code == 200
    assert client.get(THREAD + "/state?checkpoint_id=" + CHECKPOINT).status_code == 403
    assert client.post(THREAD + "/state", json={}).status_code == 403
    assert client.get(f"/api/threads/{OTHER}/state").status_code == 403
    assert forwarded == [("GET", THREAD + "/state", None, None)]


def test_exact_resume_passes_only_binding_digest_to_authorizer():
    checked = []

    async def authorize(candidate):
        checked.append(candidate)
        return True

    client, forwarded = gateway(continuation_authorizer=authorize)
    assert resume_request(client).status_code == 200
    assert checked == [APPROVAL]
    assert forwarded == [("POST", RUNS, KEY, RESUME)]


@pytest.mark.parametrize("outside", ["thread", "query", "attempt", "model", "key_header", "initial_key",
                                      "checkpoint_mismatch", "checkpoint_missing", "extra_field",
                                      "extra_metadata", "two_interrupts", "oversized_reply"])
def test_resume_rejects_outside_shape_before_authorization(outside):
    body, key, path = deepcopy(RESUME), KEY, RUNS
    if outside == "thread":
        path = f"/api/threads/{OTHER}/runs"
    elif outside == "query":
        path += "?allow_resume=true"
    elif outside == "attempt":
        body["metadata"]["ceo_agent_attempt_id"] = OTHER
    elif outside == "model":
        body["config"]["configurable"]["model_name"] = "another-model"
    elif outside == "key_header":
        key = OTHER
    elif outside == "initial_key":
        key = body["metadata"]["ceo_continuation_key"] = ATTEMPT
    elif outside == "checkpoint_mismatch":
        body["checkpoint_id"] = OTHER
    elif outside == "checkpoint_missing":
        del body["checkpoint_id"]
    elif outside == "extra_field":
        body["input"] = {"messages": []}
    elif outside == "extra_metadata":
        body["metadata"]["unapproved"] = True
    elif outside == "two_interrupts":
        body["command"]["resume"]["b2" * 16] = REPLY
    elif outside == "oversized_reply":
        body["command"]["resume"][INTERRUPT] = "r" * 2049

    async def unexpected(_):
        pytest.fail("out-of-scope request reached continuation authority")

    client, forwarded = gateway(continuation_authorizer=unexpected)
    assert resume_request(client, body, key, path).status_code == 403
    assert forwarded == []


@pytest.mark.parametrize("invalid_model", ['"another-model"', "NaN"])
def test_initial_dispatch_rejects_duplicate_json_keys(invalid_model):
    client, forwarded = gateway()
    raw = json.dumps(initial_request_body()).replace('"model_name":', f'"model_name": {invalid_model}, "model_name":')
    response = client.post(RUNS, content=raw, headers={"Content-Type": "application/json", "Idempotency-Key": ATTEMPT})
    assert response.status_code == 403
    assert forwarded == []


@pytest.mark.parametrize("raw", ["NaN", "null", "[]", '{"checkpoint_id": false}',
                                 '{"checkpoint_id": null,' + json.dumps(RESUME)[1:],
                                 "[" * 1024 + "null" + "]" * 1024])
def test_resume_rejects_invalid_json_or_body_type_without_authorization(raw):
    async def unexpected(_):
        pytest.fail("invalid JSON reached continuation authority")

    client, forwarded = gateway(continuation_authorizer=unexpected)
    response = client.post(RUNS, content=raw, headers={"Content-Type": "application/json", "Idempotency-Key": KEY})
    assert response.status_code == 403
    assert forwarded == []


def test_resume_rejects_duplicate_idempotency_headers():
    async def unexpected(_):
        pytest.fail("ambiguous key reached continuation authority")

    client, forwarded = gateway(continuation_authorizer=unexpected)
    response = client.post(RUNS, json=RESUME, headers=[("Idempotency-Key", KEY), ("Idempotency-Key", OTHER)])
    assert response.status_code == 403
    assert forwarded == []


@pytest.mark.parametrize("unapproved", ["parent", "checkpoint", "interrupt", "reply", "key"])
def test_resume_rejects_well_formed_but_unapproved_binding(unapproved):
    body, key = deepcopy(RESUME), KEY
    if unapproved == "parent":
        body["metadata"]["ceo_parent_run_id"] = OTHER
    elif unapproved == "checkpoint":
        body["checkpoint_id"] = body["metadata"]["ceo_checkpoint_id"] = OTHER
    elif unapproved == "interrupt":
        body["command"]["resume"] = {"b2" * 16: REPLY}
    elif unapproved == "reply":
        body["command"]["resume"][INTERRUPT] = REPLY + "!"
    elif unapproved == "key":
        key = body["metadata"]["ceo_continuation_key"] = OTHER

    client, forwarded = gateway(continuation_authorizer=approve_exact)
    assert resume_request(client, body, key).status_code == 403
    assert forwarded == []


def test_authorizer_failure_and_non_boolean_result_fail_closed():
    async def unavailable(_):
        raise RuntimeError("source unavailable")

    async def truthy(_):
        return "true"

    for authorizer in (unavailable, truthy):
        client, forwarded = gateway(continuation_authorizer=authorizer)
        assert resume_request(client).status_code == 403
        assert forwarded == []


def test_resume_defers_every_replay_to_host_admission_and_source_state():
    admitted, source_known, head = False, True, CHECKPOINT
    checked = []

    async def authorize(candidate):
        checked.append(candidate)
        if candidate != APPROVAL or not source_known:
            return False
        return admitted or candidate["checkpoint_id"] == head

    client, forwarded = gateway(continuation_authorizer=authorize)
    assert resume_request(client).status_code == 200
    admitted, head = True, OTHER
    assert resume_request(client).status_code == 200
    admitted, source_known, head = False, False, CHECKPOINT
    assert resume_request(client).status_code == 403
    assert checked == [APPROVAL, APPROVAL, APPROVAL]
    assert forwarded == [("POST", RUNS, KEY, RESUME)] * 2


def test_configured_continuation_does_not_expand_initial_dispatch():
    async def unexpected(_):
        pytest.fail("initial dispatch reached continuation authority")

    client, forwarded = gateway(continuation_authorizer=unexpected)
    initial = initial_request_body()
    assert client.post(RUNS, json=initial, headers={"Idempotency-Key": ATTEMPT}).status_code == 200
    assert client.post(RUNS, json=initial, headers={"Idempotency-Key": KEY}).status_code == 403
    wrong_prompt = deepcopy(initial)
    wrong_prompt["input"]["messages"][0]["content"] = "unapproved"
    assert client.post(RUNS, json=wrong_prompt, headers={"Idempotency-Key": ATTEMPT}).status_code == 403
    assert forwarded == [("POST", RUNS, ATTEMPT, initial)]


def test_submit_resume_binds_native_top_level_checkpoint(monkeypatch):
    threads = DeerFlowThreads(8001)
    calls = []

    def request(method, path, body, *, headers):
        calls.append((method, path, body, headers))
        return {"thread_id": ATTEMPT, "run_id": OTHER, "status": "pending", "metadata": RESUME["metadata"],
                "total_input_tokens": 0, "total_output_tokens": 0, "total_tokens": 0, "llm_call_count": 0}

    monkeypatch.setattr(threads, "_request", request)
    receipt = threads.submit_resume(ATTEMPT, PARENT, CHECKPOINT, INTERRUPT, REPLY, MODEL, KEY)
    assert receipt["run_id"] == OTHER
    assert calls == [("POST", RUNS, RESUME, {"Idempotency-Key": KEY})]
