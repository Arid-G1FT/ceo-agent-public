import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import UUID, uuid4

import pytest

from adapters.executors.deerflow.threads import DeerFlowThreads


@pytest.fixture
def gateway():
    calls = []
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append((self.command, self.path, json.loads(body) if body else None,
                          self.headers.get("Idempotency-Key")))
            status, value = replies.pop(0)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if status == 307:
                self.send_header("Location", "/unexpected")
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        do_POST = do_GET = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield DeerFlowThreads(server.server_port), calls, replies
        finally:
            server.shutdown()
            thread.join()


def test_create_replay_and_resume_return_only_a_thread_receipt(gateway):
    client, calls, replies = gateway
    attempt = str(uuid4())
    marker = {"ceo_agent_attempt_id": attempt}
    response = {"thread_id": attempt, "metadata": marker, "status": "idle",
                "created_at": "2026-11-18T00:00:00Z", "values": {"messages": ["private"]}}
    replies.extend([(200, response)] * 3)
    expected = {"thread_id": attempt, "created_at": response["created_at"]}
    assert client.create(attempt) == client.create(attempt) == client.resume(attempt) == expected
    payload = {"thread_id": attempt, "metadata": marker}
    assert calls == [("POST", "/api/threads", payload, None)] * 2 + [("GET", "/api/threads/" + attempt, None, None)]


@pytest.mark.parametrize("field", ["thread_id", "metadata"])
def test_rejects_wrong_thread_or_attempt_marker(gateway, field):
    client, _, replies = gateway
    attempt = str(uuid4())
    value = {"thread_id": attempt, "metadata": {"ceo_agent_attempt_id": attempt}, "created_at": "date"}
    value[field] = str(uuid4()) if field == "thread_id" else {}
    replies.append((200, value))
    with pytest.raises(ValueError, match="thread receipt"):
        client.create(attempt)


def test_errors_and_redirects_never_replay_elsewhere(gateway):
    client, calls, replies = gateway
    attempt = str(uuid4())
    for status in [307, 404]:
        replies.append((status, {"detail": "private failure"}))
        with pytest.raises(RuntimeError, match=f"^DeerFlow HTTP {status}$"):
            client.resume(attempt)
    with pytest.raises(ValueError):
        client.resume("../unrelated")
    assert len(calls) == 2


def owned_thread(attempt):
    return {"thread_id": attempt, "created_at": "2026-11-18T00:00:00Z",
            "metadata": {"ceo_agent_attempt_id": attempt}}


def run_response(attempt, run, status="running"):
    return {"thread_id": attempt, "run_id": run, "metadata": {"ceo_agent_attempt_id": attempt},
            "status": status, "llm_call_count": 0, "total_tokens": 0,
            "total_input_tokens": 0, "total_output_tokens": 0, "kwargs": {"input": "private"}}


def test_submit_replay_and_poll_one_run(gateway):
    client, calls, replies = gateway
    attempt, run = str(uuid4()), str(uuid4())
    active = run_response(attempt, run)
    replies.extend([(200, owned_thread(attempt)), (200, active)] * 2)
    complete = dict(active, status="success", total_tokens=18, total_input_tokens=13,
                    total_output_tokens=5, llm_call_count=1)
    replies.append((200, complete))
    first = client.submit_run(attempt, "synthetic question", "local-model")
    assert client.submit_run(attempt, "synthetic question", "local-model") == first
    assert first == {k: v for k, v in active.items() if k not in ("metadata", "kwargs")}
    assert client.get_run(attempt, run) == {k: v for k, v in complete.items() if k not in ("metadata", "kwargs")}
    assert calls[:2] == calls[2:4]
    path = f"/api/threads/{attempt}"
    assert calls[0] == ("GET", path, None, None)
    method, route, body, key = calls[1]
    assert (method, route, key) == ("POST", f"{path}/runs", attempt)
    assert body["metadata"] == {"ceo_agent_attempt_id": attempt}
    assert body["config"]["configurable"]["model_name"] == "local-model"
    message, = body["input"]["messages"]
    assert (message["role"], message["content"]) == ("user", "synthetic question")
    assert str(UUID(message["id"])) == message["id"]
    assert calls[-1] == ("GET", f"{path}/runs/{run}", None, None)


def test_replay_with_changed_model_keeps_key_and_changes_input_identity(gateway):
    client, calls, replies = gateway
    attempt, run = str(uuid4()), str(uuid4())
    replies.extend([(200, owned_thread(attempt)), (200, run_response(attempt, run)),
                    (200, owned_thread(attempt)), (409, {"detail": "private"})])
    client.submit_run(attempt, "same question", "first")
    with pytest.raises(RuntimeError, match="^DeerFlow HTTP 409$"):
        client.submit_run(attempt, "same question", "second")
    first, second = calls[1], calls[3]
    assert first[3] == second[3] == attempt
    assert first[2]["input"]["messages"][0]["id"] != second[2]["input"]["messages"][0]["id"]


def test_rejects_foreign_thread_before_dispatch_and_invalid_input_before_network(gateway):
    client, calls, replies = gateway
    attempt = str(uuid4())
    replies.append((200, dict(owned_thread(attempt), metadata={})))
    with pytest.raises(ValueError, match="thread receipt"):
        client.submit_run(attempt, "synthetic", "model")
    for prompt, model in [("  ", "model"), ("synthetic", "")]:
        with pytest.raises(ValueError):
            client.submit_run(attempt, prompt, model)
    with pytest.raises(ValueError):
        client.get_run(attempt, "../foreign")
    assert len(calls) == 1


@pytest.mark.parametrize(("field", "invalid"), [
    ("thread_id", str(uuid4())), ("run_id", str(uuid4())), ("status", "done"),
    ("llm_call_count", True), ("total_tokens", -1), ("metadata", {}),
])
def test_poll_rejects_mismatched_or_malformed_run_receipt(gateway, field, invalid):
    client, _, replies = gateway
    attempt, run = str(uuid4()), str(uuid4())
    replies.append((200, {**run_response(attempt, run), field: invalid}))
    with pytest.raises(ValueError, match="run receipt"):
        client.get_run(attempt, run)


@pytest.mark.parametrize("code", [202, 204])
def test_cancel_wait_returns_transport_receipt_only(gateway, code):
    client, calls, replies = gateway
    attempt, run = str(uuid4()), str(uuid4())
    replies.extend([(200, run_response(attempt, run)), (code, None)])
    assert client.cancel_run(attempt, run) == code
    assert calls[-1] == ("POST", f"/api/threads/{attempt}/runs/{run}/cancel?wait=true", None, None)


def test_cancel_checks_run_ownership_before_post(gateway):
    client, calls, replies = gateway
    attempt, run = str(uuid4()), str(uuid4())
    replies.append((200, run_response(str(uuid4()), run)))
    with pytest.raises(ValueError, match="run receipt"):
        client.cancel_run(attempt, run)
    assert len(calls) == 1


@pytest.mark.parametrize("framing", ["length", "close", "chunked"])
@pytest.mark.parametrize("size", [63, 64, 65, 129])
def test_json_response_byte_boundary_closes_connection(monkeypatch, framing, size):
    import io
    from http.client import HTTPResponse
    from types import SimpleNamespace
    from adapters.executors.deerflow import threads
    monkeypatch.setattr(threads, "MAX_JSON_RESPONSE_BYTES", 64, raising=False)
    text = "界"*((size-2)//3)+"x"*((size-2)%3)
    payload = json.dumps(text, ensure_ascii=False).encode("utf8")
    assert len(payload) == size
    headers = b"Content-Length: "+str(size).encode()+b"\r\n" if framing == "length" else b""
    body = payload
    if framing == "chunked":
        headers = b"Transfer-Encoding: chunked\r\n"
        pieces = (payload[:11],payload[11:])
        body = b"".join(hex(len(part))[2:].encode()+b"\r\n"+part+b"\r\n" for part in pieces)+b"0\r\n\r\n"
    stream = io.BytesIO(b"HTTP/1.1 200 OK\r\n"+headers+b"\r\n"+body)
    response = HTTPResponse(SimpleNamespace(makefile=lambda *args:stream))
    response.begin()
    reads, closed = [], []
    read = response.read
    def tracked(amount=None):
        reads.append(amount)
        return read(amount)
    response.read = tracked
    def close():
        closed.append(True)
    connection = SimpleNamespace(request=lambda *args:None, getresponse=lambda:response, close=close)
    monkeypatch.setattr(threads, "HTTPConnection", lambda *args, **kwargs:connection)
    if size > 64:
        with pytest.raises(ValueError, match="JSON response exceeds"):
            threads.DeerFlowThreads(1234)._request("GET", "/api/test")
    else:
        assert threads.DeerFlowThreads(1234)._request("GET", "/api/test") == text
    assert reads == [65] and closed == [True] and stream.closed


def test_json_short_known_length_is_rejected_even_when_prefix_is_valid_json(monkeypatch):
    import io
    from http.client import HTTPResponse
    from types import SimpleNamespace
    from adapters.executors.deerflow import threads
    stream = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n{}")
    response = HTTPResponse(SimpleNamespace(makefile=lambda *args:stream))
    response.begin()
    closed = []
    connection = SimpleNamespace(request=lambda *args:None, getresponse=lambda:response,
                                 close=lambda:closed.append(True))
    monkeypatch.setattr(threads, "HTTPConnection", lambda *args, **kwargs:connection)
    with pytest.raises(ValueError, match="Incomplete DeerFlow JSON"):
        threads.DeerFlowThreads(1234)._request("GET", "/api/test")
    assert closed == [True] and stream.closed


def test_json_limit_preserves_status_only_and_explicit_artifact_limits(monkeypatch):
    from types import SimpleNamespace
    from adapters.executors.deerflow import threads
    reads, closed, responses_closed = [], [], []
    def read(amount):
        reads.append(amount)
        return b"abcd"[:amount]
    class Response(SimpleNamespace):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            responses_closed.append(True)
    response = Response(status=202, read=read)
    connection = SimpleNamespace(request=lambda *args:None, getresponse=lambda:response, close=lambda:closed.append(True))
    monkeypatch.setattr(threads, "HTTPConnection", lambda *args, **kwargs:connection)
    client = threads.DeerFlowThreads(1234)
    assert client._request("POST", "/cancel", status_only=True) == 202 and not reads
    response.status = 200
    assert client._request("GET", "/artifact", byte_limit=4) == b"abcd"
    with pytest.raises(ValueError, match="Artifact exceeds"):
        client._request("GET", "/artifact", byte_limit=3)
    assert reads == [5,4] and closed == [True,True,True]
    assert responses_closed == [True,True,True]
