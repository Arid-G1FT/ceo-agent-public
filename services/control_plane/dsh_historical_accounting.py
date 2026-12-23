"""Read evidence from an original local project. No model, live seat, auth dialog, invoice assumption or write."""
from fastapi import HTTPException
from . import native_bootstrap_meter as boot,native_direct_meter as direct,native_planning_recovery_meter as hot
from .host_common import fingerprint as fp

RETURNED={"OBSERVED","OBSERVED_REJECTED"}


def _valid_window(db,pid,key,mode,name,initial):
    rows=db.list("settings","setting_id",key+pid)
    if not rows:return None
    if len(rows)!=1:raise ValueError("ambiguous owner")
    r=rows[0];t=r["terms"]; d=t["digest"]; ref=fp([mode,pid,d]);payload=dict(digest=d,method="WINDOWS_HELLO")
    if initial:payload["verified_at"]=r["verified_at"]
    if not (hot.signed_value(t) and t["mode"]==mode and t["project_id"]==pid and r["stamp"]==ref and hot._event(db,pid,ref,name,payload)):
        raise ValueError("original owner decision unavailable")
    return r


def _native_total(row):
    detail=row.get("reported_usage")
    if not isinstance(detail,dict) or detail.get("coverage")!="COMPLETE":return None
    n=detail.get("reported_total"); steps=detail.get("steps"); witness=row.get("usage_steps")
    if not(type(n) is int and n>=0 and isinstance(steps,list) and steps and isinstance(witness,list) and len(witness)==len(steps)):
        return None
    if any(not isinstance(d,dict) or not isinstance(w,(list,tuple)) or len(w)!=3 or
           [d.get("step"),d.get("input"),d.get("output")]!=list(w) or type(d.get("reported_total")) is not int or
           d["reported_total"]<0 for d,w in zip(steps,witness,strict=True)):return None
    if len({w[0] for w in witness})!=len(witness) or sum(d["reported_total"] for d in steps)!=n:return None
    return n


def _hot_phase(db,pid,kind,owner,direct_rows,r,probe):
    b=r["basis"]; prev=direct_rows.get(b["previous_ticket"]); phase=r["phase"]
    if not(owner and prev and b["project_id"]==pid and b["kind"]==kind and b["original_window"]==prev["direct_window"]==owner["window"]
           and b["recovery_digest"]==owner["digest"] and prev["kind"]=="planning" and
           r["external_cost_status"]=="PENDING" and r["billed_micros"] is None):return None
    target=owner["exact_candidate"]
    if target and (b["candidate_digest"],b["session_ref"],b["startup_receipt"],b["previous_ticket"])!=(
            target["digest"],target["session_ref"],target["startup_receipt"],owner["previous"]["ticket"]):return None
    if (owner["previous"] is None)!=(target is None):return None
    if kind=="proposal":
        q=owner["business_successor"]
        if not q or not target or not probe or b["probe"]!=probe["proof"] or b["candidate_digest"]!=probe["basis"]["candidate_digest"] or b["previous_ticket"]!=probe["basis"]["previous_ticket"] or (
            b["owner_event"],b["business_digest"],b["new_ticket"],b["packet"],b["actor"])!=(fp([hot.MODE,pid,owner["digest"]]),q["digest"],q["new_ticket"],q["packet_ref"],target["actor"]):return None
    if not hot.event_ok(db,pid,kind,b,"RESERVED",{}):return None
    started=hot.event_ok(db,pid,kind,b,"STARTED",{})
    if phase in {"QUEUED","ARMED"}:return "BEFORE_SEND" if not started else None
    if not started:return None
    if phase=="STARTED":return phase if "dispatch" in r and r["dispatch"] is None and not r.get("provider_ref") else None
    if phase in RETURNED:
        values=hot.source_values(r,kind)
        if r["proof"]==hot._proof(db,pid,kind,b,phase,values)[1] and hot.event_ok(db,pid,kind,b,phase,values):return phase
    return None


def project_report(db,pid):
    try:
        result=_project(db,pid)
        if result is not None:
            from .native_execution_funding import readback
            generation=readback(db,pid)
            if generation is not None:
                # Keep the original/hot subtotal unchanged, separately label this new generation.
                result["execution_generation"]=generation
        return result
    except (HTTPException,KeyError,TypeError,ValueError,AttributeError,IndexError):return None


def _project(db,pid):
    bootstrap=_valid_window(db,pid,boot._KEY,boot._MODE,"NATIVE_INITIAL_PROBE_WINDOW_APPROVED",True)
    original=_valid_window(db,pid,direct._OWNER,direct.MODE,"NATIVE_EXTERNAL_WINDOW_APPROVED",False)
    if not bootstrap and not original:return None
    rows=[]; prior={}
    if bootstrap:
        r=bootstrap
        for v in db.list("settings","bootstrap_grant",r["stamp"]):
            i=v["index"]
            if (type(i) is not int or not 0<=i<len(r["terms"]["pending"]) or v["setting_id"]!=fp([boot._MODE,r["stamp"],i])
                    or v["session"]!=r["terms"]["pending"][i]["proposed_session"]):return None
            rows.append(v)
    if original:
        for v in db.list("settings","direct_window",original["terms"]["digest"]):
            if v["project_id"]!=pid or v["setting_id"]!=direct._row_id(pid,v["key"]):return None
            prior[v["key"]]=v;rows.append(v)
    try:owner=hot.read_owner(db,pid)
    except (HTTPException,KeyError,ValueError,TypeError): owner=None
    observed=[r for r in rows if r["phase"] in RETURNED]
    unsettled=sum(r["phase"] not in RETURNED|{"NEVER_SENT"} for r in rows)
    held=before=unknown=0; unverified=[]; probe=None
    for kind in ("probe","proposal"):
        rid=hot._row(pid,kind); records=db.list("settings","setting_id",rid)
        for r in records:
            if len(records)!=1 or r.get("project_id")!=pid or r.get("setting_id")!=rid:
                unknown+=1;continue  # do not expose cross-project raw values
            try:phase=_hot_phase(db,pid,kind,owner,prior,r,probe)
            except (HTTPException,KeyError,TypeError,ValueError,AttributeError):phase=None
            if phase in RETURNED:
                observed.append(r)
                if kind=="probe" and phase=="OBSERVED":probe=r
            elif phase=="STARTED":held+=1
            elif phase=="BEFORE_SEND":before+=1
            elif r.get("phase") in RETURNED:unverified.append(r)
            else:unknown+=1
    known=[n for r in observed if (n:=_native_total(r)) is not None]
    raw=[n for r in unverified if (n:=_native_total(r)) is not None]
    return dict(observed_turns=len(observed),turns_with_total=len(known),unresolved_turns=unsettled+held,started_unsettled_recovery_turns=held,
                recovery_reservations_before_send=before,unverified_recovery_turns=len(unverified)+unknown,unverified_recovery_returned_turns=len(unverified),
                unverified_recovery_phase_unknown_turns=unknown,unverified_recovery_turns_with_total=len(raw),unverified_recovery_reported_subtotal=sum(raw) if raw else None,
                observed_complete_turn_total=sum(known) if known else None,all_turns_total=sum(known) if known and len(known)==len(observed) and not(unsettled or held or before or unverified or unknown) else None,
                provider_cost_status="PENDING",billed_micros=None)
