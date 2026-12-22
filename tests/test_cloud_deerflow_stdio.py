"""DF2B: actual OS pipes, bounded lifetime, and no ambiguous-write replay."""
import asyncio
from base64 import b64decode
from io import BytesIO
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time

import httpx2 as httpx
import pytest

from test_cloud_deerflow_channel import modules


INSTANCE = "00000000-0000-4000-8000-000000000014"
SCOPE = "00000000-0000-4000-8000-000000000001"
RELEASE = "a" * 64
SCOPE_HASH = "b" * 64
ENTRY_HASH = "d" * 64
RELEASE_NAME = "ceo-release-fixture123"
PROTOCOL = "ceo-deerflow-stdio/v1"
POPEN = subprocess.Popen


@pytest.fixture
def pipe_peer(tmp_path, monkeypatch):
    from adapters.executors.deerflow import cloud_channel as client
    calls, children = [], []
    record = tmp_path / "requests.jsonl"
    script = tmp_path / "peer.py"
    script.write_text('''import json, os, sys, time
mode, nonce, release, scope_hash, record = sys.argv[1:]
hello = {"protocol":"ceo-deerflow-stdio/v1", "nonce":nonce,
         "release_sha256":release, "scope_sha256":scope_hash}
if mode == "bad_nonce": hello["nonce"] = "0" * 32
if mode == "bad_release": hello["release_sha256"] = "0" * 64
if mode == "bad_scope": hello["scope_sha256"] = "0" * 64
if mode == "banner": print("Welcome", flush=True)
print(json.dumps(hello), flush=True)
if mode == "blocked_write": time.sleep(30)
for line in sys.stdin.buffer:
    request = json.loads(line)
    with open(record, "ab") as out: out.write(line)
    if mode == "lost_ack": sys.exit(7)
    if mode == "stall": time.sleep(30)
    if mode == "stderr_flood":
        os.write(2, b"synthetic-private-diagnostic" * 8192)
        time.sleep(30)
    reply = {"seq":request["seq"], "status":200,
             "content_type":"application/json", "body_base64":"e30="}
    if mode == "wrong_seq": reply["seq"] += 1
    if mode == "bad_status": reply["status"] = True
    if mode == "bad_body": reply["body_base64"] = "AB=="
    raw = json.dumps(reply).encode() + b"\\n"
    if mode == "duplicate": raw = b'{"seq":1,"seq":1}\\n'
    if mode == "oversize": raw = b"x" * (3 * 1024 * 1024 + 2)
    if mode == "partial":
        sys.stdout.buffer.write(raw[:-1]); sys.stdout.buffer.flush(); sys.exit(0)
    if mode == "chunked":
        for start in range(0, len(raw), 7):
            sys.stdout.buffer.write(raw[start:start+7]); sys.stdout.buffer.flush()
    else:
        sys.stdout.buffer.write(raw); sys.stdout.buffer.flush()
''', encoding="utf-8")

    def start(mode="chunked", timeout=5, **overrides):
        def launch(argv, **options):
            calls.append((argv, options))
            command = shlex.split(argv[-1])
            nonce = command[-1]
            child = POPEN([sys.executable, "-B", "-u", str(script), mode, nonce,
                           RELEASE, SCOPE_HASH, str(record)], **options)
            children.append(child)
            return child
        monkeypatch.setattr(client.subprocess, "Popen", launch)
        args = dict(instance_id=INSTANCE, identity_file=tmp_path / "synthetic-key",
                    release_name=RELEASE_NAME, release_sha256=RELEASE,
                    entry_sha256=ENTRY_HASH,
                    scope_id=SCOPE, scope_sha256=SCOPE_HASH, timeout=timeout)
        args.update(overrides)
        return client.SSHExchange(**args)

    yield start, calls, children, record
    for child in children:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream is not None:
                stream.close()


def test_owned_ssh_pipe_binds_exact_release_scope_and_reaps_on_close(pipe_peer):
    start, calls, children, record = pipe_peer
    with start() as exchange:
        from adapters.executors.deerflow.cloud_channel import OperatorTransport
        with httpx.Client(transport=OperatorTransport(exchange), base_url="http://127.0.0.1") as api:
            assert api.get("/api/v1/system/status").json() == {}
            assert api.post("/api/v2/host/results", json={"synthetic": True}).status_code == 200
        assert children[0].poll() is not None  # Closing the owning HTTP transport closes SSH too.
    assert len(calls) == 1 and children[0].poll() is not None
    argv, options = calls[0]
    assert options["shell"] is False
    assert "-T" in argv and "StrictHostKeyChecking=yes" in argv
    assert "BatchMode=yes" in argv and "IdentitiesOnly=yes" in argv
    assert "-F" in argv and "none" in argv
    assert argv[-2] == INSTANCE + "@ssh.railway.com"
    remote = shlex.split(argv[-1])
    assert remote[:5] == ["exec", "/usr/local/bin/python", "-I", "-B", "-c"]
    from adapters.executors.deerflow.cloud_channel import _ENTRY_BOOTSTRAP
    assert remote[5] == _ENTRY_BOOTSTRAP
    assert remote[6:9] == [RELEASE_NAME, ENTRY_HASH, SCOPE] and len(remote[9]) == 32
    requests = [json.loads(x) for x in record.read_bytes().splitlines()]
    assert [x["seq"] for x in requests] == [1, 2]
    assert json.loads(b64decode(requests[1]["body_base64"])) == {"synthetic": True}


@pytest.mark.parametrize("mode", ["bad_nonce", "bad_release", "bad_scope", "banner"])
def test_unbound_handshake_never_forwards_business_request(pipe_peer, mode):
    start, _, children, record = pipe_peer
    with pytest.raises((ValueError, OSError)):
        start(mode)
    assert children and children[0].poll() is not None
    assert not record.exists()


@pytest.mark.parametrize("mode", ["lost_ack", "wrong_seq", "duplicate", "oversize", "partial", "stall", "stderr_flood",
                                  "bad_status", "bad_body"])
def test_ambiguous_or_invalid_response_closes_without_replay(pipe_peer, mode):
    start, calls, children, record = pipe_peer
    started = time.monotonic()
    with start(mode, timeout=1.5) as exchange:
        request = {"seq": 1, "method": "POST", "path": "/api/v2/host/results", "body_base64": "e30="}
        with pytest.raises((ValueError, OSError, TimeoutError)) as error:
            exchange(request)
        assert "synthetic-private-diagnostic" not in str(error.value)
        assert children[0].poll() is not None
        with pytest.raises(OSError):
            exchange(request)
    assert time.monotonic() - started < 5
    assert len(calls) == 1 and children[0].poll() is not None
    assert len(record.read_bytes().splitlines()) == 1


def test_blocked_stdin_obeys_same_absolute_deadline(pipe_peer):
    start, _, children, record = pipe_peer
    started = time.monotonic()
    with start("blocked_write", timeout=1.5) as exchange:
        with pytest.raises((TimeoutError, OSError)):
            exchange({"seq": 1, "method": "POST", "path": "/api/v2/host/results", "body_base64": "A" * 1400000})
    assert time.monotonic() - started < 5
    assert children[0].poll() is not None and not record.exists()


@pytest.mark.parametrize("override", [{"instance_id": "-oProxyCommand=bad"},
    {"release_name": "ceo-release-good;bad"}, {"release_name": "../other"},
    {"scope_id": "../scope"}, {"release_sha256": "unknown"},
    {"scope_sha256": "unknown"}, {"entry_sha256": "unknown"},
    {"timeout": 0}, {"timeout": 901}])
def test_invalid_binding_is_rejected_before_starting_a_process(pipe_peer, override):
    start, calls, _, _ = pipe_peer
    with pytest.raises(ValueError):
        start(**override)
    assert not calls


class Output:
    def __init__(self):
        self.bytes = BytesIO()
        self.closed = False
    def write(self, raw): self.bytes.write(raw)
    async def drain(self): pass
    def close(self): self.closed = True
    async def wait_closed(self): pass


def test_remote_stdio_uses_existing_gate_and_closes_at_eof(modules):
    operator, channel = modules
    from datetime import datetime, timedelta, timezone
    scope = operator.OperatorScope(project_id="00000000-0000-4000-8000-000000000001",
        task_id="00000000-0000-4000-8000-000000000002", identity={"agent_id":"pipe",
        "provider_session_id":"synthetic", "harness":"codex"}, role="worker",
        expires_at=datetime.now(timezone.utc)+timedelta(seconds=30), max_requests=5, claim_key="fixed")
    async def run():
        requests = channel.OperatorChannel(scope, object())
        reader = asyncio.StreamReader(limit=channel.MAX_FRAME+1)
        reader.feed_data(b'{"seq":1,"method":"POST","path":"/api/v1/projects","body_base64":"e30="}\n')
        reader.feed_eof()
        writer = Output()
        await channel.serve_stdio(requests, reader, writer, nonce="c"*32,
                                  release_sha256=RELEASE, scope_sha256=SCOPE_HASH)
        messages = [json.loads(x) for x in writer.bytes.getvalue().splitlines()]
        assert messages[0] == {"protocol":PROTOCOL,"nonce":"c"*32,
                               "release_sha256":RELEASE,"scope_sha256":SCOPE_HASH}
        assert messages[1]["status"] == 403
        assert requests.closed and writer.closed
    asyncio.run(run())


@pytest.mark.parametrize("disconnect", [b"", b"unexpected pipelined request"])
def test_remote_disconnect_cancels_and_joins_inflight_request(modules, disconnect):
    _, channel = modules
    class Gate:
        def remaining_seconds(self): return 10
    async def run():
        entered, cancelled, committed = asyncio.Event(), asyncio.Event(), []
        class Requests:
            gate = Gate()
            closed = False
            async def request(self, frame):
                entered.set()
                try:
                    await asyncio.sleep(0.4)
                    committed.append(frame)
                    return {"seq": 1, "status": 200, "content_type": "application/json", "body_base64": "e30="}
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
        reader = asyncio.StreamReader(limit=channel.MAX_FRAME+1)
        reader.feed_data(b'{"seq":1,"method":"POST","path":"/api/v2/host/results","body_base64":"e30="}\n')
        requests, writer = Requests(), Output()
        operation = asyncio.create_task(channel.serve_stdio(requests, reader, writer,
            nonce="c"*32, release_sha256=RELEASE, scope_sha256=SCOPE_HASH))
        await entered.wait()
        if disconnect:
            reader.feed_data(disconnect)
        reader.feed_eof()
        try:
            with pytest.raises(OSError, match="disconnected|unsolicited"):
                await asyncio.wait_for(operation, timeout=0.2)
        finally:
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
        assert cancelled.is_set() and not committed
        assert len(writer.bytes.getvalue().splitlines()) == 1  # Handshake only.
        assert requests.closed and writer.closed
    asyncio.run(run())


@pytest.mark.parametrize("raw", [b'{"seq":1}', b'{}\n', b'{"seq":1,"seq":2}\n', b'x'*(3*1024*1024+2)])
def test_remote_stdio_rejects_partial_ambiguous_or_oversize_before_dispatch(modules, raw):
    _, channel = modules
    class Gate:
        def remaining_seconds(self): return 2
    class Requests:
        gate = Gate()
        closed = False
        async def request(self, frame): pytest.fail("malformed frame reached dispatch")
    async def run():
        reader = asyncio.StreamReader(limit=channel.MAX_FRAME+1)
        reader.feed_data(raw)
        reader.feed_eof()
        requests, writer = Requests(), Output()
        with pytest.raises((ValueError, OSError)):
            await channel.serve_stdio(requests, reader, writer, nonce="c"*32,
                                      release_sha256=RELEASE, scope_sha256=SCOPE_HASH)
        assert requests.closed and writer.closed
    asyncio.run(run())
