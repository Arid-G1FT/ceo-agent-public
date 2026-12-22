"""No credentials, processes, network, or actual provider in the broker unit tests."""
from multiprocessing import Pipe
from threading import Thread
from uuid import uuid4

import pytest
from fastapi import HTTPException

from services.control_plane.codex_account import AccountCheckFailure
from services.control_plane.codex_session import Reply, TurnFailure, TurnNotStarted
from services.control_plane.planning.contracts import ImportedUsage


class Stub:
    account_failure = last_turn_failure = None

    def __init__(self, desktop):
        self.threads, self.controls = {}, {}
        self.closed = False

    def bind_account(self, binding):
        self.binding = binding

    def seat(self, model):
        sid = str(uuid4())
        self.threads[sid] = model
        self.controls[sid] = {"model": model}
        return sid

    def live(self):
        return not self.closed

    def confirmed(self):
        return self.live()

    def preflight_turn(self, sid):
        if sid not in self.threads:
            raise AccountCheckFailure("ACCOUNT_CHANGED")

    def turn(self, sid, packet):
        usage = ImportedUsage(ref="codex:turn")
        if packet == 1:
            raise TurnNotStarted("CONNECTION_UNAVAILABLE")
        if packet == 2:
            raise TurnFailure(usage, "UPSTREAM_UNAVAILABLE")
        if packet == 3:
            raise OSError("private")
        return Reply("turn", {"actor": sid}, usage)

    def close(self):
        self.closed = True


def link(bank):
    from services.control_plane.native_broker import Link
    parent, child = Pipe()
    Thread(target=bank.listen, args=(parent,), daemon=True).start()
    return Link(child)


def test_only_same_live_desktop_can_rebind_without_new_seats(monkeypatch):
    from services.control_plane import native_broker as broker
    monkeypatch.setattr(broker, "Client", Stub)
    bank = broker.Bank(None)
    first = link(bank)
    epoch = first.epoch()
    assert epoch and epoch != broker.Bank(None).epoch
    client = first.open()
    sid = client.seat("model")
    assert client.live() and client.confirmed() and client.threads == {sid: "model"}
    assert client.controls[sid] == {"model": "model"}
    first.close()
    second = link(bank)
    assert second.epoch() == epoch
    back = second.resume(client.ref)
    assert back.threads == client.threads and back.controls == client.controls
    assert back.turn(sid, {}).answer == {"actor": sid}
    with pytest.raises(HTTPException):
        second.resume(str(uuid4()))
    with pytest.raises(HTTPException):
        second.call("read", client.ref)
    assert not hasattr(back, "rpc")
    back.close()
    with pytest.raises(HTTPException):
        second.resume(client.ref)
    second.close()
    bank.close()


def test_account_rejection_and_ambiguous_turns_preserve_different_semantics(monkeypatch):
    from services.control_plane import native_broker as broker
    monkeypatch.setattr(broker, "Client", Stub)
    bank = broker.Bank(None)
    transport = link(bank)
    client = transport.open()
    sid = client.seat("model")
    with pytest.raises(AccountCheckFailure) as error:
        client.preflight_turn("missing")
    assert error.value.reason == "ACCOUNT_CHANGED"
    client.preflight_turn(sid)
    with pytest.raises(TurnNotStarted):
        client.turn(sid, 1)
    with pytest.raises(TurnFailure) as failed:
        client.turn(sid, 2)
    assert failed.value.usage.ref == "codex:turn" and failed.value.reason == "UPSTREAM_UNAVAILABLE"
    with pytest.raises(OSError) as unknown:
        client.turn(sid, 3)
    assert "private" not in str(unknown.value)
    transport.close()
    assert not client.live()
    bank.close()


def _isolated_service(managed):
    """Test only the process boundary. No real services or accounts."""
    from services.control_plane.native_broker import Link, send, receive
    command, channel, snapshot = managed
    with command, channel:
        link_ = Link(channel)
        if snapshot:
            next_client = link_.resume(snapshot[1])
            assert list(next_client.threads) == [snapshot[0]]
        else:
            next_client = link_.open()
            next_client.seat("model")
        sid = next(iter(next_client.threads))
        send(command, {"ready": True})
        if receive(command).strip() == "restart":
            send(command, {"_replace": [sid, next_client.ref]})
        else:
            send(command, {"result": next_client.turn(sid, {}).answer})
            next_client.close()


def test_replaces_real_service_process_and_keeps_live_private_client(monkeypatch):
    from io import BytesIO
    import json
    from services.control_plane import native_broker as broker
    from scripts.desktop_service import supervise
    monkeypatch.setattr(broker, "Client", Stub)
    bank = broker.Bank(None)
    sink = BytesIO()
    supervise(bank, _isolated_service, (), BytesIO(b"restart\nnext\n"), sink)
    note, next_ = [json.loads(line)["result"] for line in sink.getvalue().splitlines()]
    assert note["status"] == "RESTARTED" and note["before"] != note["after"]
    assert set(note) == {"status", "before", "after"}
    assert next_["actor"] and not bank.clients


def test_restart_is_available_only_in_an_inherited_private_loop():
    from types import SimpleNamespace
    from threading import Lock
    from services.control_plane.native_planning import respond
    team = SimpleNamespace(guard=Lock(), pid="id")
    assert respond(team, b'{"op":"restart"}')["error"] == 422
    def prepare():
        return {"_replace": ["internal", "only"]}
    assert respond(team, b'{"op":"restart","answer":{}}', restart=prepare)["error"] == 422
    assert respond(team, b'{"op":"restart"}', restart=prepare) == prepare()
    with team.guard:
        assert respond(team, b'{"op":"restart"}', restart=prepare)["error"] == 409


def _use_listener(sockets, ready):
    import os
    for sock in sockets:
        with sock:
            sock.listen()
            ready.send_bytes(str(os.getpid()).encode())
            conn, _ = sock.accept()
            with conn:
                conn.sendall(b"same pair")


def test_both_loopback_sockets_remain_reserved_between_service_processes():
    from contextlib import ExitStack
    from multiprocessing import get_context
    import socket
    from scripts.local_kernel import bind_pair

    context = get_context("spawn")
    with ExitStack() as stack:
        sockets = bind_pair(stack, [0, 0])
        addresses = [s.getsockname() for s in sockets]
        assert len(set(addresses)) == 2 and all(t[0] == "127.0.0.1" for t in addresses)
        for _ in range(2):
            parent, child = context.Pipe()
            process = context.Process(target=_use_listener, args=(sockets, child))
            process.start()
            child.close()
            with parent:
                for address in addresses:
                    assert parent.poll(20) and int(parent.recv_bytes()) == process.pid
                    with socket.create_connection(address, timeout=5) as conn:
                        assert conn.recv(30) == b"same pair"
            process.join(timeout=20)
            assert process.exitcode == 0
            for address in addresses:
                with socket.socket() as other, pytest.raises(OSError):
                    other.bind(address)


def test_dashboard_does_not_queue_behind_a_native_model_turn():
    from threading import Event, Lock
    from types import SimpleNamespace
    from services.control_plane.native_team import display
    from concurrent.futures import ThreadPoolExecutor
    called = Event()
    def strict(db):
        called.set()
        return {"status": "CONNECTED"}
    team = SimpleNamespace(guard=Lock(), broker=object(), launch_ref="local", view=strict)
    with ThreadPoolExecutor(1) as executor:
        with team.guard:
            result = executor.submit(display, team, None).result(timeout=1)
            assert result == {"status":"BUSY", "launch_ref":"local"}
            assert not called.is_set()
    assert display(team, None)["status"] == "CONNECTED" and called.is_set()
