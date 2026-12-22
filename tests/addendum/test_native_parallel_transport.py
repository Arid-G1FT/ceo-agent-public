"""Interleaved native stdio frames, not provider/production timing evidence."""
from concurrent.futures import ThreadPoolExecutor
import json
from queue import Queue
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.control_plane.codex_inbox import Inbox
from services.control_plane.codex_session import Client, TurnFailure, native_timing


class Wire:
    def __init__(self):
        self.output = Queue()
        self.stdout = iter(self.output.get, None)
        self.stdin = self
        self.starts = {}
        self.ready = Event()
        self.lock = Lock()

    def poll(self):
        return None

    def write(self, raw):
        frame = json.loads(raw)
        if frame.get("method") == "initialize":
            self.emit({"id": frame["id"], "result": {}})
        elif frame.get("method") == "turn/start":
            seat = frame["params"]["threadId"]
            with self.lock:
                assert seat not in self.starts, "duplicate request sent"
                self.starts[seat] = frame["id"]
                if len(self.starts) == 3:
                    self.ready.set()

    def flush(self):
        pass

    def emit(self, frame):
        self.output.put(json.dumps(frame))


def session():
    wire = Wire()
    client = Client(SimpleNamespace(process=lambda *a, **kw: wire))
    client.threads = {s: "model" for s in ("red", "blue", "green")}
    return client, wire


def test_interleaved_calls_keep_seats_replies_and_usage_independent():
    client, wire = session()
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {s: pool.submit(client.turn, s, {"name": s}) for s in client.threads}
            try:
                assert wire.ready.wait(3), "all three seats must reach turn/start simultaneously"
                for n, seat in enumerate(("blue", "green", "red"), start=1):
                    turn = f"turn-{seat}"
                    def emit(method, **kwargs):
                        wire.emit({"method": method, "params": {"threadId": seat, "turnId": turn, **kwargs}})
                    wire.emit({"id": wire.starts[seat], "result": {"turn": {"id": turn}}})
                    emit("thread/tokenUsage/updated", tokenUsage={"last": {
                        "inputTokens": n, "outputTokens": 2*n, "totalTokens": 3*n}})
                    emit("item/completed", item={"type": "agentMessage", "text": json.dumps({"seat":seat})})
                    emit("turn/completed", turn={"id":turn, "status":"completed", "items":[],
                                                 "startedAt":100, "completedAt":103})
                for n, seat in enumerate(("blue", "green", "red"), start=1):
                    reply = futures[seat].result(2)
                    assert reply.answer == {"seat":seat}
                    assert reply.native_timing == {"started_at":100, "completed_at":103}
                    assert reply.usage.source_ref == f"codex:{seat}:turn-{seat}"
                    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (n, 2*n)
            finally:
                wire.output.put(None)
    finally:
        wire.output.put(None)


@pytest.mark.parametrize("fields", [{}, {"startedAt": True, "completedAt": 5},
                              {"startedAt": 22, "completedAt": 20},
                              {"startedAt": 20, "completedAt": 22, "durationMs": 9000}])
def test_missing_or_inconsistent_native_timing_is_not_guessed(fields):
    assert native_timing(fields) is None


def test_turn_bounds_come_only_from_provider_fields():
    assert native_timing({"startedAt": 20, "completedAt": 22, "durationMs": 1780}) == {
        "started_at": 20, "completed_at": 22, "duration_ms": 1780}


def test_disconnect_releases_every_waiter_without_replaying():
    client, wire = session()
    with ThreadPoolExecutor(max_workers=3) as pool:
        all_calls = [pool.submit(client.turn, s, {}) for s in client.threads]
        try:
            assert wire.ready.wait(3)
        finally:
            wire.output.put(None)
        for call in all_calls:
            with pytest.raises(HTTPException):
                call.result(1)
        assert len(wire.starts) == 3


def test_rpc_and_turn_routes_reject_unknown_ids_and_ignore_retired_replies():
    routes = Inbox()
    with routes.listen("alpha"):
        seat_queue = routes.current
        with routes.listen() as key:
            assert routes.route({"id": key, "result": {}})
            assert routes.current.get_nowait() == {"id": key, "result": {}}
            assert not routes.route({"id": key + 1, "result": {}})
            assert not routes.route({"id": True, "result": {}})
        assert routes.current is seat_queue
        assert routes.route({"id": key, "result": {}})  # delayed RPC, never to a model turn
        with pytest.raises(HTTPException, match="already has an in-flight turn"):
            with routes.listen("alpha"):
                pytest.fail("duplicate seat acquired")
        routes.completed("alpha", "old")
        late = {"method": "turn/completed", "params": {"threadId": "alpha", "turn": {"id": "old"}}}
        assert routes.route(late) and seat_queue.empty()
        assert routes.route({"method": "item/completed", "params": {"threadId": "alpha", "turnId": "current"}})
        assert seat_queue.get_nowait()["params"]["turnId"] == "current"
        assert not routes.route({"method": "item/completed", "params": {"threadId": "unknown"}})
        routes.uncertain("alpha")
    assert routes.route(late)
    with pytest.raises(HTTPException, match="requires reconciliation"):
        with routes.listen("alpha"):
            pytest.fail("unknown request replayed")


def test_cancelled_turn_is_measured_without_poisoning_healthy_siblings():
    client, wire = session()
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {s: pool.submit(client.turn, s, {}) for s in client.threads}
        try:
            assert wire.ready.wait(3)
            for seat in reversed(wire.starts):
                turn = "t-" + seat
                wire.emit({"id": wire.starts[seat], "result": {"turn": {"id": turn}}})
                base = {"threadId": seat, "turnId": turn}
                wire.emit({"method": "thread/tokenUsage/updated", "params": {**base, "tokenUsage": {
                    "last": {"inputTokens": 5, "outputTokens": 2, "totalTokens": 7}}}})
                wire.emit({"method": "item/completed", "params": {**base, "item": {
                    "type": "agentMessage", "text": "{}"}}})
                wire.emit({"method": "turn/completed", "params": {**base, "turn": {
                    "id": turn, "status": "interrupted" if seat == "red" else "completed", "items": []}}})
            with pytest.raises(TurnFailure) as failed:
                futures["red"].result(2)
            assert failed.value.usage.source_ref == "codex:red:t-red"
            assert failed.value.usage.input_tokens == 5
            for seat in ["green", "blue"]:
                assert futures[seat].result(2).turn == "t-" + seat
        finally:
            wire.output.put(None)
