"""Retain live, ephemeral Codex transports across a supervised service replacement.

The only peer is a directly spawned Kernel, over a fresh anonymous pipe. No
listener, pickle protocol, arbitrary app-server methods, or persisted session.
"""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import uuid4

from fastapi import HTTPException

from .codex_account import UNSENT_REASONS, AccountBinding, AccountCheckFailure
from .codex_session import Client, Reply, TurnFailure, TurnNotStarted, native_timing
from .planning import require
from .planning.contracts import ImportedUsage

LIMIT = 16 << 20


def send(pipe, packet):
    raw = json.dumps(packet, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > LIMIT:
        raise OSError("oversized private frame")
    pipe.send_bytes(raw)


def receive(pipe):
    return json.loads(pipe.recv_bytes(LIMIT))


def _calls(calls, threads):
    require(isinstance(calls, (list, tuple)) and 1 <= len(calls) <= 3, "expected 1-3 native seats", 422)
    seats = set()
    for entry in calls:
        require(isinstance(entry, (list, tuple)) and len(entry) == 2, "invalid native batch entry", 422)
        sid, packet = entry
        require(isinstance(sid, str) and sid in threads, "no matching native seat", 403)
        require(sid not in seats and isinstance(packet, dict), "invalid native batch entry", 422)
        seats.add(sid)
    return tuple((sid, packet) for sid, packet in calls)


def _outcome(future):
    try:
        reply = future.result()
        value = {"turn": reply.turn, "answer": reply.answer, "usage": reply.usage.model_dump(mode="json")}
        if reply.native_timing is not None:
            value["native_timing"] = reply.native_timing
        return value
    except TurnNotStarted as exc:
        return {"unsent": exc.reason}
    except TurnFailure as exc:
        return {"failed": exc.reason, "usage": exc.usage.model_dump(mode="json"), "compacted": exc.compacted}
    except Exception:
        # Once submitted, any other error (including a lost terminal event) has unknown cost.
        # Neither exception text nor a retry crosses this boundary.
        return {"unknown": True}


def _run_batch(client, args):
    require(len(args) == 1, "invalid native batch", 422)
    calls = _calls(args[0], client.threads)
    require(getattr(client, "correlated_turns", False) is True, "transport cannot correlate turns", 409)
    try:
        for sid, _ in calls:
            client.preflight_turn(sid)
    except (AccountCheckFailure, TurnNotStarted) as exc:
        # No work submitted yet, so every seat is definitively unsent.
        return [[sid, {"unsent": TurnNotStarted(exc.reason).reason}] for sid, _ in calls]
    # Before submission, no request can have reached the native client.
    replies = [[sid, {"unsent": "CONNECTION_UNAVAILABLE"}] for sid, _ in calls]
    try:
        pool = ThreadPoolExecutor(max_workers=len(calls))
    except (RuntimeError, OSError):
        return replies
    pending = []
    try:
        for index, (sid, packet) in enumerate(calls):
            # submit() can enqueue work before raising during OS thread creation.
            # Treat only this disputed request as unknown; do not submit later slots.
            replies[index][1] = {"unknown": True}
            try:
                future = pool.submit(client.turn, sid, packet)
            except (RuntimeError, OSError):
                break
            pending.append((index, future))
        for index, future in pending:
            replies[index][1] = _outcome(future)
    finally:
        pool.shutdown(wait=True)
    return replies


def _decode_outcome(sid, value):
    keys = set(value) if isinstance(value, dict) else set()
    if keys == {"unknown"} and value["unknown"] is True:
        return None
    if keys == {"unsent"} and value["unsent"] in UNSENT_REASONS:
        return TurnNotStarted(value["unsent"])
    failed = keys == {"failed", "usage", "compacted"}
    if not failed and keys - {"native_timing"} != {"turn", "answer", "usage"}:
        raise ValueError
    usage = ImportedUsage.model_validate(value["usage"], strict=True)
    turn = usage.ref.removeprefix("codex:")
    source = None if usage.status == "UNAVAILABLE" else f"codex:{sid}:{turn}"
    if not turn or usage.ref != "codex:" + turn or usage.source_ref != source or usage.from_dot:
        raise ValueError
    if failed:
        error = TurnFailure(usage, value["failed"], compacted=value["compacted"])
        if error.reason != value["failed"] or type(value["compacted"]) is not bool:
            raise ValueError
        return error
    if turn != value["turn"] or not (value["answer"] is None or isinstance(value["answer"], dict)):
        raise ValueError
    timing = value.get("native_timing")
    if "native_timing" in value:
        # Use the same bounds and duration check as the native receiver. Reject extra/coerced fields.
        if not isinstance(timing, dict) or native_timing({"startedAt": timing.get("started_at"),
                "completedAt": timing.get("completed_at"), "durationMs": timing.get("duration_ms")}) != timing:
            raise ValueError
    return Reply(turn, value["answer"], usage, timing)


def _decode_batch(calls, rows):
    try:
        if not isinstance(rows, list) or len(rows) != len(calls):
            raise ValueError
        result = []
        for (sid, _), row in zip(calls, rows):
            if not isinstance(row, list) or len(row) != 2 or row[0] != sid:
                raise ValueError
            result.append((sid, _decode_outcome(sid, row[1])))
        # The full frame, original seat order and every individual receipt are valid at this point.
        # Duplicate provider turn identities cannot be charged or applied to *any* competing owner.
        # A uniquely bound sibling receipt remains attributable; neither kind is ever retried here.
        counts = Counter(reply.usage.ref for _, reply in result if isinstance(reply, (Reply, TurnFailure)))
        return tuple((sid, None if isinstance(reply, (Reply, TurnFailure)) and counts[reply.usage.ref] > 1
                      else reply) for sid, reply in result)
    except (TypeError, ValueError, KeyError):
        raise OSError("invalid private batch response") from None


class Bank:
    """Only this process holds the official client and its in-memory account binding."""

    def __init__(self, desktop):
        self.desktop = desktop
        self.binding = AccountBinding()
        # Public lifetime marker, not an identity or bearer. The binding never leaves this process.
        self.epoch = str(uuid4())
        self.clients = {}
        self.originals = {}

    def _dispatch(self, op, ref, args):
        if op == "epoch" and ref is None and not args:
            return self.epoch
        if op == "open" and not ref:
            require(len(self.clients) < 2, "previous connection still pending")
            client = Client(self.desktop)
            try:
                client.bind_account(self.binding)
            except Exception:
                client.close()
                raise
            key = str(uuid4())
            self.clients[key] = client
            return key
        client = self.clients.get(ref)
        require(client, "unknown connection", 403)
        if op == "close":
            self.originals.pop(ref, None)
            self.clients.pop(ref).close()
            return
        if op == "resume":
            require(client.confirmed(), "not live", 403)
            return [client.threads, client.controls]
        if op == "seat":
            sid = client.seat(*args)
            return [sid, client.controls[sid]]
        if op == "turn_many_tracked":
            from .native_late_receipt import Originals
            require(len(args)==2, "invalid tracked batch", 422)
            calls = _calls(args[0],client.threads)
            cache = self.originals.setdefault(ref, Originals())
            cache.begin(calls,args[1])
            rows = _run_batch(client,[calls])
            cache.finish(_decode_batch(calls, rows),args[1])
            return rows
        if op == "peek_terminal":
            require(len(args)==2 and isinstance(args[0],str) and args[0] in client.threads,
                    "not the original private seat", 403)
            require(client.confirmed(), "original private account and seats no longer verified", 403)
            # This path runs no turn and reads no other subject.
            source = self.originals.get(ref)
            return source.peek(*args) if source else None
        if op == "turn_many":
            return _run_batch(client, args)
        if op == "turn":
            reply = client.turn(*args)
            return [reply.turn, reply.answer, reply.usage.model_dump(mode="json")]
        if op == "preflight_turn":
            return client.preflight_turn(*args)
        if op == "confirmed":
            return client.confirmed()
        if op == "live":
            return client.live()
        raise HTTPException(403, "invalid transport operation")

    def _reply(self, request):
        op, ref, args = request
        try:
            response = {"value": self._dispatch(op, ref, args)}
        except TurnNotStarted as exc:
            response = {"unsent": exc.reason}
        except TurnFailure as exc:
            response = {"failed": exc.reason, "usage": exc.usage.model_dump(mode="json"), "compacted": exc.compacted}
        except AccountCheckFailure as exc:
            response = {"account": exc.reason}
        except HTTPException as exc:
            response = {"error": exc.status_code}
        except (OSError, TimeoutError, ValueError, TypeError, KeyError):
            response = {"interrupted": True}
        if client := self.clients.get(ref):
            response.update(account_failure=client.account_failure, last_turn_failure=client.last_turn_failure)
        return response

    def listen(self, pipe):
        with pipe:
            try:
                while True:
                    send(pipe, self._reply(receive(pipe)))
            except (EOFError, OSError, ValueError):
                return

    def close(self):
        for client in self.clients.values():
            client.close()
        self.clients.clear()
        self.originals.clear()


class Link:
    def __init__(self, pipe):
        self.pipe, self.lock = pipe, Lock()

    def call(self, op, ref, *args, client=None):
        with self.lock:
            try:
                send(self.pipe, [op, ref, args])
                data = receive(self.pipe)
            except (EOFError, OSError, ValueError):
                self.close()
                raise OSError("private transport unavailable") from None
        if op in ("turn_many", "turn_many_tracked", "peek_terminal"):
            # Only per-seat outcomes may declare a sent/unsent turn in a batch.
            keys = set(data) - {"account_failure", "last_turn_failure"} if isinstance(data, dict) else set()
            valid = (keys == {"value"} or (keys == {"interrupted"} and data["interrupted"] is True)
                     or (keys == {"error"} and type(data["error"]) is int and 400 <= data["error"] < 600))
            if not valid:
                raise OSError("invalid private batch frame")
        if client:
            client.account_failure = data.get("account_failure")
            client.last_turn_failure = None if op in ("turn_many","turn_many_tracked","peek_terminal") else data.get("last_turn_failure")
        if "unsent" in data:
            raise TurnNotStarted(data["unsent"])
        if "failed" in data:
            raise TurnFailure(ImportedUsage.model_validate(data["usage"]), data["failed"],
                              compacted=data.get("compacted") is True)
        if "account" in data:
            raise AccountCheckFailure(data["account"])
        if "error" in data:
            raise HTTPException(data["error"], "private desktop request rejected")
        if "value" not in data:
            raise OSError("native request interrupted")
        return data["value"]

    def epoch(self):
        return self.call("epoch", None)

    def open(self):
        return Connected(self, self.call("open", None))

    def resume(self, ref):
        client = Connected(self, ref)
        client.threads, client.controls = self.call("resume", ref, client=client)
        return client

    def close(self):
        self.pipe.close()


class Connected:
    account_failure = last_turn_failure = None

    def __init__(self, link, ref):
        self.link, self.ref = link, ref
        self.threads, self.controls = {}, {}

    def seat(self, model):
        sid, record = self.link.call("seat", self.ref, model, client=self)
        self.threads[sid], self.controls[sid] = model, record
        return sid

    def live(self):
        try:
            return self.link.call("live", self.ref, client=self)
        except (HTTPException, OSError):
            return False

    def confirmed(self):
        return self.link.call("confirmed", self.ref, client=self)

    def preflight_turn(self, sid):
        self.link.call("preflight_turn", self.ref, sid, client=self)

    def receipt_origin(self):
        from .host_common import fingerprint
        if not hasattr(self, "_original_receipt_origin"):
            self._original_receipt_origin = fingerprint(["private-native-bank/1",self.link.epoch(),self.ref])
        return self._original_receipt_origin

    def turn_many_tracked(self, calls, subjects):
        calls = _calls(calls, self.threads)
        rows = self.link.call("turn_many_tracked", self.ref, calls, subjects, client=self)
        return _decode_batch(calls,rows)

    def peek_terminal(self, sid, subject):
        from .native_late_receipt import decode
        require(sid in self.threads, "not the original private seat", 403)
        return decode(sid,subject,self.link.call("peek_terminal",self.ref,sid,subject,client=self))

    def turn_many(self, calls):
        """Dispatch bound seats once; None means unknown, never authority to resubmit."""
        calls = _calls(calls, self.threads)
        rows = self.link.call("turn_many", self.ref, calls, client=self)
        return _decode_batch(calls, rows)

    def turn(self, sid, packet):
        turn, answer, usage = self.link.call("turn", self.ref, sid, packet, client=self)
        return Reply(turn, answer, ImportedUsage.model_validate(usage))

    def close(self):
        try:
            self.link.call("close", self.ref)
        except (HTTPException, OSError):
            pass
