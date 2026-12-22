"""Exercise real SQLite reader contention and the serialized private command boundary."""
import sqlite3
from threading import Lock
from types import SimpleNamespace

import pytest

from services.control_plane import native_planning
from services.control_plane.store import Store


@pytest.mark.parametrize("release", [True, False])
def test_commit_busy_is_bounded_to_the_original_transaction(tmp_path, monkeypatch, release):
    store = Store(tmp_path / "test.db")
    connect = sqlite3.connect
    reader = connect(store.path)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM events").fetchall()
    calls = []

    class Writer(sqlite3.Connection):
        def commit(self):
            calls.append(self)
            try:
                return super().commit()
            except sqlite3.OperationalError as exc:
                assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY and self.in_transaction
                if release:
                    reader.close()
                raise

    monkeypatch.setattr(sqlite3, "connect", lambda path, **_: connect(path, timeout=0.02, factory=Writer))

    def write():
        with store.connect() as db:
            db.execute("INSERT INTO events(event_id,project_id,data) VALUES('once','p','{}')")

    try:
        if release:
            write()
        else:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                write()
        assert len(calls) == 2 and calls[0] is calls[1]
    finally:
        reader.close()
    with connect(store.path) as check:
        assert check.execute("SELECT count(*) FROM events").fetchone()[0] == int(release)


def test_private_channel_survives_sqlite_error_and_does_not_repeat_turn(monkeypatch):
    team = SimpleNamespace(guard=Lock())
    calls = []

    def run(_, body):
        calls.append(body["op"])
        if body["op"] == "next":
            raise sqlite3.OperationalError("private path")
        return "ready"

    monkeypatch.setattr(native_planning, "command", run)
    failed = native_planning.respond(team, b'{"op":"next"}')
    assert failed["error"] == 503 and "private path" not in failed["reason"]
    assert native_planning.respond(team, b'{"op":"board"}') == {"result": "ready"}
    assert calls == ["next", "board"]
