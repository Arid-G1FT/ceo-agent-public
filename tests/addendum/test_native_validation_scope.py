"""Count real SQLite opens without depending on runner speed. Only the test database is used."""
import sqlite3

import pytest
from fastapi import HTTPException

from services.control_plane import native_reconnect, windows_consent
from tests.addendum.test_native_mission_recovery import after_expiry, finished, interrupted, pilot, ready, state


def test_revalidation_shares_a_connection_not_a_result_or_a_read_lock(interrupted, monkeypatch):
    p = interrupted
    after_expiry(p, monkeypatch)
    shown, _ = native_reconnect.offer(p.db, p.team, state(p))
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: None)
    link = native_reconnect.accept(p.db, p.team, shown["digest"], None)
    snapshot = state(p)
    first, second = link["expired"]
    connect = sqlite3.connect
    opens, operations = [], []

    def counted(*args, **kwargs):
        connection = connect(*args, **kwargs)
        opens.append(connection)
        connection.set_trace_callback(lambda sql: operations.append(sql.split()[0]))
        return connection

    monkeypatch.setattr(sqlite3, "connect", counted)
    for _ in range(2):
        assert native_reconnect.validate(p.db, snapshot) == link
        assert len(opens) == 1 and operations.count("SELECT") > 1
        assert not set(operations) - {"SELECT", "PRAGMA"}
        with pytest.raises(sqlite3.ProgrammingError):
            opens[0].execute("SELECT 1")
        opens.clear()
        operations.clear()

    # An enclosing command keeps its own connection and sees pending changes. No commit on failure.
    with pytest.raises(HTTPException):
        with p.db.transaction():
            p.db.update("attempts", first, {"status": "RUNNING"})
            native_reconnect.validate_history(p.db, snapshot)
    assert len(opens) == 1 and p.db.get("attempts", first)["status"] == "CANCELLED"
    assert native_reconnect.validate_history(p.db, snapshot) == link

    # Commit between two authority reads. No cached positive result may outlive the new evidence.
    get = p.db.get
    changed = []

    def concurrent_change(table, key):
        record = get(table, key)
        if table == "attempts" and key == first and not changed:
            writer = connect(p.db.path, timeout=0)
            try:
                with writer:
                    row = writer.execute("UPDATE attempts SET data=json_set(data, '$.status','RUNNING') "
                                         "WHERE id=?", (second,))
                    assert row.rowcount == 1
                changed.append(True)
            finally:
                writer.close()
        return record

    monkeypatch.setattr(p.db, "get", concurrent_change)
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, snapshot)
    assert changed and getattr(p.db._local, "db", None) is None
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, snapshot)
