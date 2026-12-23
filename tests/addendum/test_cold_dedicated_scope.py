"""SQLite real; miniature schema and fixture retirement outcomes only. No model or owner prompt."""
from contextlib import closing, contextmanager
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from services.control_plane import dsh_cold_scope as c

TAB=frozenset({"projects","goals","host_capabilities","planning_cases","planning_records","settings","events","orders"})


@contextmanager
def write_connection(path):
    # The SQLite connection context commits/rolls back but does not close its file.
    with closing(sqlite3.connect(path)) as conn, conn:
        yield conn


def setup(path):
    with write_connection(path) as q:
        for t in TAB:
            if t=='events':q.execute("CREATE TABLE events(project_id TEXT, data TEXT)")
            else:q.execute(f"CREATE TABLE {t}(id TEXT PRIMARY KEY,data TEXT)")
        for t in ('projects','planning_cases'):q.execute(f"INSERT INTO {t} VALUES('A','{{}}')")

class Dedicated(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"original.sqlite"
        setup(self.path)
        p=patch.object(c,'original_tables',return_value=TAB);p.start();self.addCleanup(p.stop)
    def test_exact_and_ro(self):
        with c.inspect_only(self.path) as q:
            c.dedicated(q,'A',TAB)
            with self.assertRaises(sqlite3.OperationalError):q.execute("UPDATE projects SET data='x'")
    def test_shared_before_or_after_offer_is_intact(self):
        with c.inspect_only(self.path) as q:c.dedicated(q,'A',TAB)
        with write_connection(self.path) as old:old.execute("INSERT INTO projects VALUES('B','{}')")
        with c.inspect_only(self.path) as q:
            with self.assertRaises(c.Ineligible):c.dedicated(q,'A',TAB)
        with self.assertRaises(c.Ineligible):c.Original(self.path,'A')
        with write_connection(self.path) as old:old.execute("INSERT INTO events VALUES('B','ordinary write')")
    def test_accept_secure_writes_but_reject_legacy_after_close(self):
        original=c.Original(self.path,'A')
        try:
            backup=original.backup(self.tmp.name)
            with c.inspect_only(backup) as b:c.dedicated(b,'A',TAB)
            with original.begin() as q:
                original.install(q,'a'*64)
                q.execute("INSERT INTO events VALUES('A','retirement observed')")
            with original.begin() as q:q.execute("UPDATE planning_cases SET data='{}'")
        finally:original.close()
        with closing(sqlite3.connect(self.path)) as old:
            with self.assertRaises(sqlite3.OperationalError):old.execute("INSERT INTO events VALUES('A','legacy')")
    def test_refused_retirement_rolls_back_all_fences(self):
        original=c.Original(self.path,'A')
        try:
            with self.assertRaises(c.Ineligible):
                with original.begin() as q:
                    original.install(q,'b'*64)
                    raise c.Ineligible("retirement refused")
        finally:original.close()
        with write_connection(self.path) as old:
            old.execute("INSERT INTO events VALUES('A','ordinary after refusal')")
            self.assertFalse(old.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger'").fetchone())
    def test_nonplanning_or_foreign_events_rejected(self):
        for t,insert in [('events',"INSERT INTO events VALUES('B','')"),('orders',"INSERT INTO orders VALUES('order','{}')")]:
            with write_connection(self.path) as old:old.execute(insert)
            with self.assertRaises(c.Ineligible):c.Original(self.path,'A')
            with write_connection(self.path) as old:old.execute(f"DELETE FROM {t}")
