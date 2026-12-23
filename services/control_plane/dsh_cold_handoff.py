"""Recover the *ordinary verified desktop writer* on the same physical file, not a business/seat grant.

Disabled for non-migrated stores. A copied DB, URL, guessed digest, or portable credential is
insufficient. An incomplete recovery remains fail-closed; this module never sends paid requests.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from threading import Lock

from .dsh_cold_scope import check, identity, inspect_only
from .host_common import fingerprint

_MARK="ceo_verified_cold_epoch"
_LOCAL=None
_LOCK=Lock()
_KINDS=("COLD_OWNER_APPROVED","COLD_PRIOR_OPERATOR_RETIRED","COLD_NORMAL_WRITER_HANDOFF")


def _proof_dir(physical):
    from . import owner_runtime
    check(os.name=="nt","owner's Windows installation required")
    root=owner_runtime._root().parent/"cold-normal-writer"
    check(root.resolve()==root,"redirected private authority root")
    return root/fingerprint(["cold-normal-writer",list(physical)])


def _load(physical):
    from . import owner_runtime
    path=_proof_dir(physical)/"continuity.dpapi"
    return json.loads(owner_runtime._crypt(owner_runtime._read_file(path),decrypt=True))


def _publish(value):
    """Create once. Never overwrite. A shutdown before SQLite commits leaves at most inert evidence."""
    from . import owner_runtime
    proof=_proof_dir(value["file"])
    if not proof.exists():
        owner_runtime._private_dir(proof)
    path=proof/"continuity.dpapi"
    if path.exists():
        check(_load(value["file"])==value,"another durable writer generation exists")
        return
    raw=json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()
    data=owner_runtime._crypt(raw)
    check(0<len(data)<=owner_runtime.MAX_RECEIPT,"invalid protected receipt")
    # Publish complete bytes only; Windows os.rename fails if the destination already exists.
    import tempfile
    stage=None
    try:
        with tempfile.NamedTemporaryFile(dir=proof,delete=False) as f:
            stage=Path(f.name);f.write(data);f.flush();os.fsync(f.fileno())
        os.rename(stage,path)
    finally:
        if stage and stage.exists():stage.unlink()


def _event(q, pid, event_id, kind):
    row=q.execute("SELECT data FROM events WHERE project_id=? AND event_id=?",(pid,event_id)).fetchone()
    check(row is not None,"missing original continuity evidence")
    value=json.loads(row[0]);check(value["event_type"]==kind and value["event_id"]==event_id and value["project_id"]==pid,
                                   "incorrect continuity source")
    return value["payload"]


def verify(q,value,path,pid,instance,build):
    check(set(value)=={"schema","project","instance","build","scope","file","origin","plan","result",
                       "held","proof","retirement","event","plan_ref","review","review_ref"} and value["schema"]=="DEDICATED_NORMAL_WRITER_V1" and
         (value["project"],value["instance"],value["build"],value["file"])==(pid,instance,build,list(identity(path))),
         "different project, release, instance or physical store")
    check(q.execute(f"SELECT epoch FROM {_MARK}").fetchone()[0]==value["scope"],"different writer epoch")
    check(value["event"]==fingerprint(["cold-normal-handoff-v1",{k:v for k,v in value.items() if k!="event"}]),
          "invalid normal handoff digest")
    a=_event(q,pid,value["scope"],_KINDS[0]);r=_event(q,pid,value["retirement"],_KINDS[1])
    check(a==dict(scope=value["scope"],method="WINDOWS_HELLO",original=value["origin"],normal_writer_build=build)
          and r==dict(scope=value["scope"],original=value["origin"],provider_cancelled="NOT_VERIFIED") and
          _event(q,pid,value["event"],_KINDS[2])==value,
          "inconsistent owner or retirement evidence")
    check(value["result"] in {"REVIEW_PLAN","PROPOSE","AWAITING_APPROVAL"} and
          value["proof"]==fingerprint([pid,value["scope"],value["plan"],value["plan_ref"],value["result"],value["held"],value["review"],value["review_ref"]]),
          "not an accepted handoff")
    n,m=q.execute("SELECT count(*),count(CASE WHEN id=? THEN 1 END) FROM projects",(pid,)).fetchone()
    check(n==m==1,"not the dedicated project")
    old=q.execute("SELECT data FROM settings WHERE id=?",(value["held"],)).fetchone()
    check(old is not None and json.loads(old[0])["phase"]=="STARTED","original unresolved charge disappeared")
    original=q.execute("SELECT data FROM planning_records WHERE id=?",(value["plan"],)).fetchone()
    check(original is not None and (o:=json.loads(original[0]))["project_id"]==pid and o["kind"]=="PROPOSE" and
          o["stamp"]==value["plan_ref"]==fingerprint(o["answer"]),"missing accepted source proposal")
    if value["result"]=="REVIEW_PLAN":
        check(value["review"] is None and value["review_ref"] is None,"no review in the narrow scope")
    else:
        review=q.execute("SELECT data FROM planning_records WHERE id=?",(value["review"],)).fetchone()
        want="ACCEPT" if value["result"]=="AWAITING_APPROVAL" else "RETURN"
        check(review is not None and (v:=json.loads(review[0]))["project_id"]==pid and v["kind"]=="REVIEW_PLAN" and
              v["record_id"]!=o["record_id"] and v["actor"]!=o["actor"] and v["answer"]["verdict"]==want and
              v["stamp"]==fingerprint(v["answer"])==value["review_ref"], "no exact independent review original")
        closure=_event(q,pid,fingerprint([value["scope"],"review-closed",v["native_source"]]),"COLD_INDEPENDENT_REVIEW_CLOSED")
        check(closure==dict(review=v["record_id"],proposal=o["record_id"],native_receipt=v["native_source"],
                            verdict=want,implementation_approved=False),"unverified independent planning receipt")
    return True


@contextmanager
def _own_process_slot(path):
    """One running normal writer generation; automatically released on process exit."""
    import ctypes as c
    from ctypes import wintypes as w
    k=c.WinDLL("kernel32",use_last_error=True)
    k.CreateEventW.argtypes=[c.c_void_p,w.BOOL,w.BOOL,w.LPCWSTR];k.CreateEventW.restype=w.HANDLE
    k.CloseHandle.argtypes=[w.HANDLE];k.CloseHandle.restype=w.BOOL
    c.set_last_error(0)
    h=k.CreateEventW(None,True,False,"Local\\CEO-Dedicated-Normal-Writer-"+fingerprint(identity(path)));err=c.get_last_error()
    check(h,"unable to retain writer instance")
    try:
        check(err!=183,"another normal writer already owns this store")
        yield
    finally:k.CloseHandle(h)


@contextmanager
def normal_writer(path,instance,build,pid):
    """Invoked from local_kernel.serve. No direct capability or JSON is accepted from a request."""
    global _LOCAL
    path=Path(path)
    from contextlib import closing
    import sqlite3
    # Preserve normal un-migrated startup (including migration-neutral link semantics).
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as q:
        migrated=q.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",(_MARK,)).fetchone()
    if migrated is None:
        yield
        return
    from scripts.local_kernel import ROOT,verify_release
    from .owner_return import windows_interactive_file_owner
    check(os.name=="nt" and windows_interactive_file_owner(path,interactive=False),
          "original local Windows owner installation required")
    verify_release(ROOT,build)
    value=_load(identity(path))
    with _own_process_slot(path):
        with inspect_only(path) as q:verify(q,value,path,pid,instance,build)
        with _LOCK:
            check(_LOCAL is None,"a normal writer is already installed in this process")
            _LOCAL=(os.getpid(),path,identity(path),value['scope'])
        try:yield
        finally:
            with _LOCK:_LOCAL=None


def bind_connection(q,path):
    """Called for ordinary SQLite connections; no default fallback and no auth from state supplied by clients."""
    with _LOCK:
        ref=_LOCAL
    if ref is None:return
    actual=Path(path)
    if ref[0]!=os.getpid() or actual!=ref[1] or identity(actual)!=ref[2]:return
    def current():
        with _LOCK:
            same=_LOCAL is ref
        return ref[3] if same and os.getpid()==ref[0] and identity(actual)==ref[2] else ""
    q.create_function("ceo_current_private_writer_v1",0,current)
