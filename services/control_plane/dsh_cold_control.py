"""Private bounded recovery orchestration. Never accept a network-provided actor, cost, or raw owner event."""
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
from packages.contracts.schemas import now
from . import dsh_cold_desktop as native,dsh_cold_scope as core,dsh_cold_handoff as transfer
from . import native_admission,native_direct_meter as direct,windows_consent,workbench_owner
from .dsh_cold_intent import Intent,PrivateStore,actor,pins
from .host_common import fingerprint,get,locked
from .native_receipt import _events

def _record(db,pid,eid,kind,payload):
    return [(e['event_type'],e['payload']) for e in _events(db,pid) if e['event_id']==eid]==[(kind,payload)]

def scope_key(pid):return "operator:cold-recovery-v2:"+pid

def _owner(c):
    return dict(scope=c.digest,method="WINDOWS_HELLO",original=c.terms["source"],normal_writer_build=c.build)

def _retired(c):
    return dict(scope=c.digest,original=c.terms["source"],provider_cancelled="NOT_VERIFIED")

def _retired_id(c):return fingerprint([c.digest,"legacy-exited"])

def _may_retire(c,db):
    core.check(type(c) is Intent and type(db) is PrivateStore and db.source._active and db.source.live() and
               db.source.epoch==c.digest and db.source._q.in_transaction and db._local.db is db.source._q and
               c.prior.attestation==c.terms["old_process"] and
               list(core.identity(c.path))==c.terms["old_physical_file"] and c.expiry>now(),
               "not the confirmed original physical writer transaction")
    core.dedicated(db._local.db,c.project,core.original_tables(),sealed=c.digest)
    grant=get(db,"settings",scope_key(c.project))
    core.check(grant["scope"]==c.terms and c.digest==fingerprint(grant["scope"]) and
               grant["phase"]=="PENDING_RETIREMENT" and _record(db,c.project,c.digest,"COLD_OWNER_APPROVED",_owner(c)),
               "no original native owner decision for the exact source to be retired")

def _retire(c,db):
    from ctypes import wintypes as w
    _may_retire(c,db)
    old=c.prior.proc;p=c.prior.pins;k=old.k
    core.check(type(old) is native.StableProcess and old.alive(),"old verified process missing")
    h=k.OpenProcess(0x101001,False,p.pid)
    core.check(h,"retirement not permitted")
    try:
        core.check(old.stamp(h)==p.creation and old.alive(),"not the old stable process")
        k.TerminateProcess.argtypes=[w.HANDLE,w.UINT];k.TerminateProcess.restype=w.BOOL
        core.check(k.TerminateProcess(h,1) and k.WaitForSingleObject(h,10000)==0 and old.exited(),
                   "old writer not known retired")
    finally:k.CloseHandle(h)

def _backup_dir(path):
    from .owner_runtime import _private_dir
    from uuid import uuid4
    core.check(os.name=="nt","owner-private Windows backup required")
    d=path.parent/(".ceo-prior-"+uuid4().hex);_private_dir(d)
    return d


def approve(c,*,digest,consent_sha):
    core.check(type(c) is Intent,"installer's original decision required")
    from scripts.local_kernel import ROOT,verify_release
    verify_release(ROOT,c.build)
    with native.presenter(core.identity(c.path)):
        core.check(c.lock.acquire(blocking=False),"project decision is busy")
        try:
            core.check(workbench_owner._PROMPT.acquire(blocking=False),"another owner decision is active")
            try:
                shown=c.preview()
                core.check(digest==shown["digest"],"different scope was displayed")
                # Consume the exact presentation even if the owner cancels. No retries across a relaunched group.
                c._used=True
                label="核对专库恢复、四席探针、一次新规划"+("和一次独立复核" if c.review else "")
                windows_consent._confirm(c.path,consent_sha,label,shown["notice"]+"\r\n"+json.dumps(shown,ensure_ascii=False,indent=2))
            finally:workbench_owner._PROMPT.release()
            core.check(c.expiry>now() and c.prior.observe()==c.witness,"runtime changed during owner decision")
            source=core.Original(c.path,c.project); db=PrivateStore(source)
            try:
                core.check(c._compile(db)==(c.terms,c.packet),"source changed")
                backup=source.backup(_backup_dir(c.path))
                from .owner_return import ExistingOwnerStore
                core.check(c._compile(ExistingOwnerStore(backup))==(c.terms,c.packet),"backup does not match owner checkpoint")
                with db.transaction():
                    locked(db)
                    core.check(c._compile(db)==(c.terms,c.packet),"stale before exclusive transfer")
                    source.install(db._local.db,c.digest)
                    db.insert("settings",dict(setting_id=scope_key(c.project),scope=c.terms,phase="PENDING_RETIREMENT"))
                    db.event(c.project,"COLD_OWNER_APPROVED",_owner(c),c.digest)
                    _retire(c,db)
                    core.check(c.prior.proc.exited() and c.expiry>now(),"no confirmed prior retirement")
                    core.check(c._compile(db)==(c.terms,c.packet),"source changed before transfer commit")
                    db.update("settings",scope_key(c.project),{"phase":"PRIVATE_RECOVERY"})
                    db.event(c.project,"COLD_PRIOR_OPERATOR_RETIRED",_retired(c),_retired_id(c))
                c.db=db
            except BaseException:source.close();raise
        finally:c.lock.release()

def approved(c,*,original_phase=True):
    db=c.db
    core.check(type(c) is Intent and type(db) is PrivateStore and db.source._active and db.source.live() and
           db.source.epoch==c.digest==fingerprint(c.terms) and c.prior.proc.exited() and c.expiry>now() and
           not c.bank.actors,"no current claimed physical recovery writer")
    row=get(db,"settings",scope_key(c.project))
    core.check(row["scope"]==c.terms and row["phase"]=="PRIVATE_RECOVERY" and
           _record(db,c.project,c.digest,"COLD_OWNER_APPROVED",_owner(c)) and
           _record(db,c.project,_retired_id(c),"COLD_PRIOR_OPERATOR_RETIRED",_retired(c)),"missing verified transfer")
    offered=pins(c.bank,c.ids)
    core.check(all(all(v==c.terms["native_roles"][i][k] for k,v in x.items()) for i,x in enumerate(offered)),
               "native replacement changed")
    if original_phase:core.check(c._compile(db)==(c.terms,c.packet),"project no longer in original state")

def row(c,i):
    key="meter:cold-v2:"+c.tickets[i]
    hits=c.db.list("settings","setting_id",key)
    return hits[0] if len(hits)==1 else None


def paid(c,i):
    """One logical dispatch: durable RESERVED -> STARTED immediately prior to SDK, OBSERVED on full return."""
    from . import dsh_native_team as sdk
    core.check(type(i) is int and 0<=i<len(c.tickets),"step not in owner scope")
    approved(c,original_phase=i!=5)
    if i<4:
        payload=sdk._bootstrap_packet();index=i
    elif i==4:
        payload=c.packet;index=0
    else:
        from . import dsh_cold_accept as records
        payload=records.review_packet(c);index=3
    sid=c.ids[index];p=actor(sid);ticket=c.tickets[i];cap=c.terms['native_roles'][index]['sdk_output_tokens']
    key="meter:cold-v2:"+ticket
    ref=dict(project=c.project,scope=c.digest,ticket=ticket,actor=p,session=fingerprint(sid),
             kind="PROBE" if i<4 else "PROPOSE" if i==4 else "REVIEW",input_ref=fingerprint(payload),
             limit={"logical_turns":1,"sdk_requested_output":cap},original_ticket=c.old)
    db=c.db
    def current():
        approved(c,original_phase=i!=5)
        if i==5:
            from . import dsh_cold_accept as records
            core.check(records.review_packet(c)==payload,"not the accepted original")
        core.check(all(row(c,n) is not None and row(c,n)['phase']=='OBSERVED' for n in range(i)),
                   "prior recovery call unresolved; do not dispatch again")
    with db.transaction():
        locked(db); current()
        core.check(row(c,i) is None,"possibly spent call: no retry")
        db.insert('settings',dict(setting_id=key,request=ref,phase='RESERVED',external_cost='PENDING',billed_micros=None))
    def before_send():
        with db.transaction():
            locked(db);current();q=get(db,'settings',key)
            core.check(q['phase']=='RESERVED' and q['request']==ref,"stale or repeated SDK submission")
            db.update('settings',key,{'phase':'STARTED'},expected_version=q['version'])
    if i<4:reply=c.bank.probe_metered(sid,sdk_output_tokens=cap,before_send=before_send)
    else:
        core.check(c.bank.confirmed() and all(c.bank.probe_verified(x,row(c,n)["mid"]) for n,x in enumerate(c.ids)),
                   "not all fresh seats have original provider observations")
        reply=c.bank._send(sid,payload,sdk_output_tokens=cap,before_send=before_send)
    # On failure leave STARTED rather than assign a cost, retry or invent a reply.
    steps=direct.observed_steps(native_admission.recorded_driver({"seat_source_v1":"dsh"}),sid,reply)
    core.check(c.bank._seats[sid]._last_mid==reply.turn,
               "returned message is not from the booked original seat")
    eligible = i>=4 or c.bank.probe_verified(sid,reply.turn)
    with db.transaction():
        locked(db);old=get(db,'settings',key)
        # Current eligibility/expiry may now have changed. Do not erase already incurred,
        # source-confirmed usage: settlement is bounded to the original STARTED booking.
        # The next reservation separately rechecks live authority and prior semantic eligibility.
        step_ids=[fingerprint(x[0]) for x in steps]
        previous=[row(c,n) for n in range(i)]
        core.check(old['phase']=='STARTED' and old['request']==ref and
            all(r["mid"]!=reply.turn and not set(step_ids).intersection(r["steps"]) for r in previous),
            "duplicate message, accounting step or receipt")
        usage=reply.usage.model_dump()
        phase = 'OBSERVED_REJECTED' if not eligible else (
                'OBSERVED' if now()<c.expiry else 'OBSERVED_AFTER_EXPIRY')
        db.update('settings',key,dict(phase=phase,mid=reply.turn,source=usage['source_ref'],usage=usage,
                  response=fingerprint(reply.answer),steps=step_ids,step_counts=[list(x[1:]) for x in steps]),expected_version=old['version'])
    core.check(phase=='OBSERVED','usage recorded, but authorization expired or enrollment was declined; no further dispatch')
    return reply
