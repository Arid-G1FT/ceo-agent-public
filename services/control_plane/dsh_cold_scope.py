"""Read-only cold recovery preflight; never by itself establishes authority to move or retire a service."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import sqlite3


class Ineligible(RuntimeError):
    """The requested operation must not prompt, charge, migrate, or stop an operator."""


def check(condition, reason):
    if not condition:
        raise Ineligible(reason)


def identity(path):
    p = Path(path)
    check(p.is_absolute() and p.resolve(strict=True) == p and p.is_file(), "original physical file required")
    st = p.stat()
    check(st.st_dev and st.st_ino and st.st_nlink == 1, "ambiguous original file")
    return st.st_dev, st.st_ino


@contextmanager
def inspect_only(path):
    p = Path(path)
    original = identity(p)
    q = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=1.)
    q.row_factory = sqlite3.Row
    try:
        q.execute("PRAGMA query_only=ON")
        q.execute("BEGIN")
        check(original == identity(p), "file changed")
        yield q
    finally:
        q.rollback()
        q.close()


def dedicated(q, project, tables, *, sealed=None):
    """No second project, no foreign records, no post-planning state on a store-wide transition.

    Caller must run once before an offer and once under BEGIN EXCLUSIVE at decision time.
    Never reads another project's name or content into Python.
    """
    schema = {row[0] for row in q.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    if sealed is not None:
        check(schema==set(tables)|{"ceo_verified_cold_epoch"} and
              [r[0] for r in q.execute("SELECT epoch FROM ceo_verified_cold_epoch")]==[sealed],
              "not the expected original writer epoch")
        schema.remove("ceo_verified_cold_epoch")
    check(schema == set(tables), "unsupported store schema")
    for tab in ("projects", "planning_cases"):
        n, m = q.execute(f"SELECT count(*),count(CASE WHEN id=? THEN 1 END) FROM {tab}", (project,)).fetchone()
        check(n == m == 1, "one dedicated project and planning case required")
    check(not q.execute("SELECT 1 FROM events WHERE project_id IS NOT ? LIMIT 1", (project,)).fetchone(),
          "foreign event")
    for tab in ("goals", "planning_records"):
        check(not q.execute(f"SELECT 1 FROM {tab} WHERE json_extract(data,'$.project_id') IS NOT ? LIMIT 1",
                            (project,)).fetchone(), "foreign planning material")
    check(not q.execute("SELECT 1 FROM settings WHERE json_extract(data,'$.project_id') IS NOT NULL "
                        "AND json_extract(data,'$.project_id') != ? LIMIT 1", (project,)).fetchone(), "foreign setting")
    allowed = {"projects", "goals", "host_capabilities", "planning_cases", "planning_records", "settings", "events"}
    for tab in schema - allowed:
        # tables comes from installed schema; never accept an HTTP/CLI table list.
        check(tab.isidentifier(), "unexpected table name")
        check(not q.execute(f'SELECT 1 FROM "{tab}" LIMIT 1').fetchone(), "non-planning or shared store")

def original_tables():
    from .store import TABLES
    from .v2_migration import SQLITE_V2_TABLES
    return frozenset(TABLES) | frozenset(SQLITE_V2_TABLES) | {"events"}


class Original:
    """Held private writer for a *dedicated* original store; no exposed network or on-disk capability.

    An OS/WIndows consent provider above this class is mandatory.  This class cannot stop a service.
    Its durable fence distinguishes the unmodified legacy implementation from its own held connection;
    it is not access control against an administrator or different software with unrestricted SQL.
    """
    def __init__(self, path, project):
        self.path = Path(path)
        self.project = project
        self._identity = identity(self.path)
        self._file = self.path.open("rb")
        self._q = None
        self._active = False
        try:
            q = self._q = sqlite3.connect(self.path.as_uri()+"?mode=rw", uri=True, timeout=.5,
                                         isolation_level=None, check_same_thread=False)
            q.row_factory = sqlite3.Row
            check(self.live(), "not original file")
            check(q.execute("PRAGMA journal_mode").fetchone()[0] in {"delete", "truncate", "persist"},
                  "unsupported journal")
            check(q.execute("PRAGMA locking_mode=exclusive").fetchone()[0] == "exclusive", "exclusive mode required")
            q.execute("BEGIN EXCLUSIVE")
            dedicated(q, project, original_tables())
            check(q.execute("PRAGMA quick_check").fetchall()[0][0] == "ok", "source failed health check")
            q.commit()
        except BaseException:
            self.close()
            raise

    def live(self):
        if self._q is None or self._file.closed:
            return False
        st = os.fstat(self._file.fileno())
        return (st.st_dev, st.st_ino) == self._identity == identity(self.path)

    def backup(self, directory):
        # On Windows the caller first creates the OS owner-private backup directory.
        import tempfile
        check(self.live() and not self._active and not self._q.in_transaction, "no stable source")
        fd,p = tempfile.mkstemp(prefix="ceo-before-cold-", suffix=".sqlite3", dir=directory)
        os.close(fd)
        dst=sqlite3.connect(p)
        try:
            self._q.backup(dst)
            check(dst.execute("PRAGMA integrity_check").fetchall()==[("ok",)], "backup failed")
            dedicated(dst,self.project,original_tables())
        finally:
            dst.close()
        return Path(p)

    @contextmanager
    def begin(self):
        check(self.live() and not self._q.in_transaction, "original exclusive writer unavailable")
        q=self._q
        q.execute("BEGIN EXCLUSIVE")
        try:
            yield q
            check(self.live(), "original file changed")
            q.commit()
        except BaseException:
            q.rollback()
            raise

    def install(self, q, epoch):
        import re
        check(q is self._q and self.live() and q.in_transaction and not self._active and
              isinstance(epoch,str) and re.fullmatch("[0-9a-f]{64}",epoch), "scoped writer transaction required")
        dedicated(q,self.project,original_tables())
        marker="ceo_verified_cold_epoch"
        q.create_function("ceo_current_private_writer_v1",0,lambda:epoch if self._active and self.live() else "")
        q.execute(f"CREATE TABLE {marker} (epoch TEXT PRIMARY KEY)")
        q.execute(f"INSERT INTO {marker} VALUES(?)",(epoch,))
        # Once a dedicated instance has migrated, another project must not be silently added to
        # the same physical file: that would make its next safe normal startup ineligible.
        project_sql=q.execute("SELECT quote(?)",(self.project,)).fetchone()[0]
        for op in ("INSERT","UPDATE"):
            q.execute(f"""CREATE TRIGGER "ceo_only_original_project_{op}" BEFORE {op} ON projects
                  WHEN NEW.id IS NOT {project_sql} BEGIN SELECT RAISE(ABORT,'dedicated original project only'); END""")
        for table in sorted(original_tables() | {marker}):
            for op in ("INSERT","UPDATE","DELETE"):
                q.execute(f'''CREATE TRIGGER "ceo_cold_{table}_{op}" BEFORE {op} ON "{table}"
                    BEGIN SELECT CASE WHEN ceo_current_private_writer_v1() IS NOT '{epoch}'
                    THEN RAISE(ABORT,'retired original writer') END; END''')
        self._active=True
        self.epoch=epoch

    def close(self):
        self._active=False
        if self._q is not None:
            self._q.close()
            self._q=None
        self._file.close()
