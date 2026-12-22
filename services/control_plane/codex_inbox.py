"""Match native stdio replies to the request and events to the one live turn per seat."""
from contextlib import contextmanager
from queue import Queue
from threading import Lock, local

from fastapi import HTTPException


class Inbox:
    def __init__(self):
        self._lock = Lock()
        self._last_id = 0
        self._last_turn = {}
        self._uncertain = set()
        self._routes = {}
        self._closed = False
        self._local = local()

    @contextmanager
    def listen(self, seat=None):
        # Numeric RPC IDs and string seat IDs belong to disjoint namespaces.
        with self._lock:
            if self._closed:
                raise HTTPException(503, "native connection unavailable")
            if seat in self._uncertain:
                raise HTTPException(409, "native seat requires reconciliation")
            if seat is None:
                self._last_id += 1
            key = self._last_id if seat is None else seat
            if key in self._routes:
                raise HTTPException(409, "native seat already has an in-flight turn")
            inbox = self._routes[key] = Queue()
        previous = self.current
        self._local.queue = inbox
        try:
            yield key
        finally:
            self._local.queue = previous
            with self._lock:
                self._routes.pop(key)

    @property
    def current(self):
        return getattr(self._local, "queue", None)

    @property
    def last_failure(self):
        return getattr(self._local, "failure", None)

    @last_failure.setter
    def last_failure(self, reason):
        self._local.failure = reason

    def uncertain(self, seat):
        # A timeout or invalid stream is not permission to re-send an unknown turn.
        with self._lock:
            self._uncertain.add(seat)

    def completed(self, seat, turn):
        with self._lock:
            self._last_turn[seat] = turn

    def route(self, frame):
        key = frame.get("id") if "id" in frame else frame.get("params", {}).get("threadId")
        if (("id" in frame and type(key) is not int) or
                ("id" not in frame and not isinstance(key, str))):
            return False
        with self._lock:
            inbox = self._routes.get(key)
            if self._closed:
                return False
            if isinstance(key, str):
                data = frame["params"]
                turn = ((data.get("turn") or {}).get("id") if frame.get("method") == "turn/completed"
                        else data.get("turnId"))
                if key in self._uncertain or (turn and self._last_turn.get(key) == turn):
                    return True  # A retired frame never reaches another request.
            if inbox is None:
                return type(key) is int and 0 < key <= self._last_id  # retired RPC ID, e.g. delayed reply
            inbox.put(frame)
            return True

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                for inbox in self._routes.values():
                    inbox.put(None)
