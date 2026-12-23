"""Fail-closed financial exception for ONE new private, read-only planning attempt. No public endpoint.

A native owner signature does not authenticate a replacement or confer business authority.
The original interrupted turn remains booked and unpriced. No retries.
"""
from datetime import datetime
from uuid import UUID
import json
import re
import secrets

from packages.contracts.schemas import now
from . import native_admission, native_direct_meter as direct, native_dsh_interruption, native_planning, planning, windows_consent
from .host_common import fingerprint as fp,get,locked
from .planning import participant,require
from .dsh_reported_tokens import ledger

MODE="DSH_ALPHA_PROPOSAL_RECOVERY_V2"
_PREFIX="operator:isolated-alpha-proposal-recovery:"   # old terms at this key never upgraded or replaced
_KIND="NATIVE_PROPOSAL_RECOVERY_TERMS_CONFIRMED_V2"
_NOTE="原票的预留与未知外部费用保持不变。仅限同一项目、同一原生宿主和指定路由；最多一次收费的新席身份探针及一次全新只读提案，沿用原窗口剩余额度和到期时间。供应商实际请求、输入、总 tokens 及费用无硬上限。未签具体业务范围就不允许新提案。绝不重发原票、授予实施、写文件、发布或验收权限。"


def _event(db,pid,ref,kind,payload):
    with db.connect() as conn:
        hit=conn.execute("SELECT data FROM events WHERE project_id=? AND event_id=?",(pid,ref)).fetchone()
    e=json.loads(hit["data"]) if hit else {}
    return (e.get("event_type"),e.get("payload"))==(kind,payload)


def signed_value(t):
    return isinstance(t,dict) and t.get("digest")==fp({k:v for k,v in t.items() if k!="digest"})


def _staged():
    try:
        from . import dsh_planning_replacement
    except ImportError:
        require(False,"trusted private replacement adapter unavailable; no spending",403)
    return dsh_planning_replacement


def _window(db,t):
    from .dsh_native_team import DshProjectClient
    require(db.backend=="sqlite" and native_admission.controller_driver(t) is native_admission.DSH and
            type(t.client) is DshProjectClient and t.direct_external_project_id==t.client.pid==t.pid and t.mode=="INITIAL",
            "isolated, original private DSH controller required",403)
    state=native_planning.bound_roster(db,t); planning.live(db,state); eng=state["engineering"]
    require(get(db,"projects",t.pid)["status"]=="DRAFT" and not state["bindings"] and not any(eng.get(k) for k in
        ("receipt","execution","execution_link","seat_links","iteration")) and not db.list("settings","setting_id",direct.meter._WINDOW)
        and not db.list("tasks","project_id",t.pid) and not db.list("responsibility_nodes","project_id",t.pid),"not isolated pre-execution planning",403)
    rec=get(db,"settings",direct._OWNER+t.pid); w=rec["terms"]
    require(signed_value(w) and w["mode"]==direct.MODE and w["version"]==1 and w["project_id"]==t.pid and
        (w["authorization"],w["instance"],w["build"],w["launch"])==(state["authorization"],t.instance,t.build,t.launch_ref)
        and (w["api_origin"],w["provider"],w["model"],w["reasoning"])==("https://api.openai.com",*direct.ROUTE)
        and w["bill_to"]=="OWNER_SELECTED_EXTERNAL_OPENAI_API" and w["external_cost_status"]=="PENDING"
        and now()<datetime.fromisoformat(w["limits"]["expires_at"])<=datetime.fromisoformat(state["spec"]["expires_at"])
        and rec["stamp"]==fp([direct.MODE,t.pid,w["digest"]]) and _event(db,t.pid,rec["stamp"],"NATIVE_EXTERNAL_WINDOW_APPROVED",dict(digest=w["digest"],method="WINDOWS_HELLO"))
        and [(s["actor"],s["session"]) for s in w["seats"]]==[(a,fp(participant(db,a)["identity"]["provider_session_id"])) for a in t.actors],
        "original owner, scope, live window or route not verified",403)
    return state,w


def _scope(s):return fp([s["input"],s["engineering"]["scope"],s["spec"]])


def _fenced(db,t,s,w,key):
    rows=db.list("settings","direct_window",w["digest"]); call=s["calls"][-1] if s["calls"] else {}
    require(s["stage"]=="PROPOSE" and s["pending"]==key==call.get("ticket") and call["kind"]=="PROPOSE" and not call.get("receipt")
        and call["actor"]==t.actors[0]==s["spec"]["lead"] and not db.list("planning_records","record_id",key)
        and len([r for r in rows if r["phase"] not in {"OBSERVED","NEVER_SENT"}])==1
        and sum(r["phase"]!="NEVER_SENT" for r in rows)+2<=w["limits"]["logical_turns"],"not the one outstanding nonpublishing proposal with headroom",409)
    r=get(db,"settings",direct._row_id(t.pid,key)); work=planning.packet(db,s,call); pkt=direct.planning_payload(work)
    require(work["mode"]=="OFFLINE" and set(work["rights"])=={"read_materials","submit_planning_reply"} and
        (r["phase"],r["project_id"],r["key"],r["kind"],r["actor"],r["project_version"],r["session"],r["packet"],r["direct_window"])==
        ("STARTED",t.pid,key,"planning",t.actors[0],s["version"],fp(t.root),fp(pkt),w["digest"]) and
        r["original"]==direct._original(db,s,r["actor"],key,pkt,"planning") and r["billed_micros"] is None and r["cost_status"]=="PENDING","original held ticket or packet differs",403)
    result=native_dsh_interruption.inspect(db,t.pid,key); d=result["diagnostic"]
    require(isinstance(d,dict) and d["schema"]=="DSH_INTERRUPTION_V1" and d["phase"]=="WAIT_RPC"
        and d["failure_class"] in {"PIPE_CLOSED","STDOUT_EOF","LOCAL_DEADLINE","PIPE_IO"} and d["fence"]=="PROCESS_REAPED" and d["prior_zero_tool_seat"] is True
        and d["native_completed"] is False and d["matched_user_message"] is True and d["prompt_ref"] and d["prompt_ref"]==result["prompt_ref"]
        and d["session_ref"]==r["session"] and d["packet_ref"]==r["packet"] and d["startup_ref"] and type(d["native_seq"]) is int
        and type(d["prior_seq"]) is int and d["native_seq"]>d["prior_seq"] and type(d["native_turn"]) is int and result["old_outcome"]=="UNKNOWN"
        and t.client.recovery_fence(t.root,r["packet"])==dict(schema="DSH_REAPED_SEAT_V1",session_ref=r["session"],packet_ref=r["packet"],startup_ref=d["startup_ref"],
                observation_ref=d["observation_ref"],process_reaped=True),"genuine historical host observation AND original operator fence required",403)
    return dict(ticket=key,packet=r["packet"],original=r["original"],session=r["session"],prompt=d["prompt_ref"],observation=d["observation_ref"],
                startup_ref=d["startup_ref"],phase="STARTED",previous_external_cost="UNKNOWN")


def _candidate(db,t,s,w,c,previous):
    m=_staged().manifest(db,t,c,previous_ticket=previous["ticket"]); new=m["proposed"]; old=m["previous"]; sid=new["sid"]
    roster=s["engineering"]["initial_roster"]; src=w["seats"][0]["profile"]
    require(signed_value(m) and m["schema"]=="DSH_INITIAL_LEAD_SUCCESSOR_V1" and m["mode"]=="SAME_OPERATOR" and m["previous_ticket"]==previous["ticket"]
        and m["project_id"]==t.pid and m["revision"]==s["version"] and m["instance"]==t.instance and m["build"]==t.build and m["launch_ref"]==t.launch_ref
        and m["original_authorization"]==s["authorization"] and m["old_initial_digest"]==roster["digest"] and m["frozen_scope"]==_scope(s)
        and m["retained_roster"]==fp(roster["roles"][1:]) and m["original_fence"]==fp(previous) and old["actor"]==t.actors[0] and old["sid"]==t.root
        and old["exit_observed"] is True and old["startup_receipt"]==previous["startup_ref"]!=new["startup_receipt"] and str(UUID(sid))==sid
        and sid not in t.client.threads and new["actor"] not in t.actors and new["actor"]==fp(dict(harness="dsh",agent_id=sid,provider_session_id=sid))
        and new["executable"]==src["executable"] and new["archive"]==src["archive"] and all(re.fullmatch("[a-f0-9]{64}",new[k]) for k in ("overlay","startup_receipt"))
        and (new["api_origin"],new["provider"],new["model"],new["effort"])==(w["api_origin"],*direct.ROUTE)
        and type(new["sdk_output_tokens"]) is int and new["sdk_output_tokens"]==w["limits"]["sdk_requested_output_max"],"unbound replacement seat or source",403)
    return m


def _business(db,t,s,w,c,m):
    q=_staged().business_offer(db,t,c,previous_ticket=m["previous_ticket"])
    require(signed_value(q) and q["schema"]=="DSH_ONE_READONLY_PROPOSAL_V1" and q["project_id"]==t.pid
        and q["revision"]==s["version"] and q["previous_ticket"]==m["previous_ticket"]!=q["new_ticket"] and str(UUID(q["new_ticket"]))==q["new_ticket"]
        and q["proposed_actor"]==m["proposed"]["actor"] and q["candidate_digest"]==m["digest"] and q["scope"]==_scope(s)
        and q["original_authorization"]==s["authorization"] and q["role"]=="lead" and q["action"]=="ONE_NEW_READONLY_PROPOSE"
        and all(q[k] is True for k in ("no_files","no_publish","no_execution","no_general_seat","retain_old_hold"))
        and all(re.fullmatch("[0-9a-f]{64}",q[k]) for k in ("packet_ref","materials_ref"))
        and now()<datetime.fromisoformat(q["expires_at"])<=datetime.fromisoformat(w["limits"]["expires_at"]),"different or wider successor business action",403)
    return q


def read_owner(db,pid):
    rows=db.list("settings","setting_id",_PREFIX+pid)
    require(len(rows)==1,"separate recovery decision missing",403)
    r=rows[0]; a=r["terms"]
    require(signed_value(a) and a["policy"]==MODE and a["project_id"]==pid and r["stamp"]==fp([MODE,pid,a["digest"]])
            and _event(db,pid,r["stamp"],_KIND,dict(digest=a["digest"],method="WINDOWS_HELLO")),"missing or incompatible recovery decision",403)
    return a


def preview(db,t,*,previous_ticket=None,candidate=None,include_business=False):
    require(type(include_business) is bool,"explicit business option required",422)
    s,w=_window(db,t); prior=target=biz=None
    if previous_ticket is None:
        require(candidate is None and not include_business and s["stage"] in {"BASELINE","TRIAGE","PROPOSE"} and not s["pending"],"no unidentified business delegation or retrospective funding",403)
        rows=db.list("settings","direct_window",w["digest"])
        require(all(r["phase"] in {"OBSERVED","NEVER_SENT"} for r in rows) and sum(r["phase"]!="NEVER_SENT" for r in rows)+3<=w["limits"]["logical_turns"],"existing hold or not enough unused logical slots",409)
        direct._verified_window(db,t)
    else:
        prior=_fenced(db,t,s,w,previous_ticket);require(candidate is not None,"exact service-staged new seat required",403)
        m=_candidate(db,t,s,w,candidate,prior); target=dict(digest=m["digest"],session_ref=fp(m["proposed"]["sid"]),actor=m["proposed"]["actor"],startup_receipt=m["proposed"]["startup_receipt"])
        if include_business: biz=_business(db,t,s,w,candidate,m)
    a=dict(policy=MODE,project_id=t.pid,project_title=s["input"]["title"],project_goal=s["input"]["goal"],approved_planning_scope=s["engineering"]["scope"],
        materials=[{"id":i["id"],"version":i["version"]} for i in s["spec"]["materials"]],revision=s["version"],authorization=s["authorization"],window=w["digest"],scope=_scope(s),
        instance=t.instance,build=t.build,launch=t.launch_ref,initial_roster=s["engineering"]["initial_roster"]["digest"],previous=prior,exact_candidate=target,business_successor=biz,
        start_after_call_count=len(s["calls"]),max_paid_attestation_probes=1,max_new_logical_turns=1,original_limits=w["limits"],route=[w["api_origin"],*direct.ROUTE],notice=_NOTE)
    a["digest"]=fp(a)
    if db.list("settings","setting_id",_PREFIX+t.pid):
        require(read_owner(db,t.pid)==a,"只可按已签范围核验。旧窗口不能追加业务授权或补充额度。",409)
    return a


def approve(db,t,*,previous_ticket=None,candidate=None,include_business=False,digest,consent_sha,choice_id):
    from . import workbench_external_funding as dialog,workbench_owner
    require(str(UUID(str(choice_id)))==str(choice_id) and UUID(str(choice_id)).version==4,"explicit native owner gesture required",422)
    args=dict(previous_ticket=previous_ticket,candidate=candidate,include_business=include_business)
    a=preview(db,t,**args); require(a["digest"]==digest,"stale approval preview",409)
    if db.list("settings","setting_id",_PREFIX+t.pid):return read_owner(db,t.pid)
    require(workbench_owner._PROMPT.acquire(blocking=False),"another native owner action pending",409)
    key="workbench:recover-once:"+fp(str(choice_id))
    try:
        dialog._present(db,t,key,fp([MODE,t.pid,digest,str(choice_id)]))
        try:
            require(preview(db,t,**args)==a and not db.list("settings","setting_id",_PREFIX+t.pid),"changed before display",409)
            title="CEO Agent · 单次规划恢复"+("及指定新提案" if include_business else "（仅资金）")
            windows_consent._confirm(db.path,consent_sha,title,title+"\r\n"+json.dumps(a,ensure_ascii=False,indent=2))
            with db.transaction():
                locked(db);require(preview(db,t,**args)==a and not db.list("settings","setting_id",_PREFIX+t.pid),"changed during owner verification",409)
                ref=fp([MODE,t.pid,digest]);db.insert("settings",dict(setting_id=_PREFIX+t.pid,stamp=ref,terms=a,verified_at=now().isoformat()))
                db.event(t.pid,_KIND,dict(digest=digest,method="WINDOWS_HELLO"),ref)
        finally:dialog._finished(db,t,key)
    finally:workbench_owner._PROMPT.release()
    return a


def checkpoint(db,t,*,previous_ticket):
    s,w=_window(db,t); a=read_owner(db,t.pid); prior=_fenced(db,t,s,w,previous_ticket)
    require(a["window"]==w["digest"] and a["authorization"]==s["authorization"] and a["scope"]==_scope(s)
        and a["initial_roster"]==s["engineering"]["initial_roster"]["digest"] and
        (a["previous"]==prior if a["previous"] else len(s["calls"])>a["start_after_call_count"]),
        "mismatched exact ticket or a prior call cannot be covered prospectively",403)
    return dict(original=prior,recovery_funding_digest=a["digest"],status="BLOCKED_PENDING_VERIFIED_REPLACEMENT_AND_FRESH_BOOKING",can_submit=False,can_settle_original=False)


def _target(db,t,c,k):
    ctx=checkpoint(db,t,previous_ticket=k);s,w=_window(db,t); m=_candidate(db,t,s,w,c,ctx["original"])
    a=read_owner(db,t.pid)
    if a["exact_candidate"] is not None:require(a["exact_candidate"]["digest"]==m["digest"],"different replacement",403)
    return s,w,a,m


def _row(pid,kind):
    require(kind in ("probe","proposal"),"unknown recovery purpose",403)
    return "meter:isolated-alpha-recovery-"+kind+":"+fp([MODE,pid])


def _probe_key(t):return _row(t.pid,"probe")
def _proposal_key(t):return _row(t.pid,"proposal")


def occupied_slots(db,pid,original_window):
    """Even a later lawful old-turn reconciliation cannot refill consumed recovery slots."""
    rows=[(k,r) for k in ("probe","proposal") for r in db.list("settings","setting_id",_row(pid,k))]
    if not rows:return 0
    from .dsh_historical_accounting import _hot_phase
    owner=read_owner(db,pid); prior={r["key"]:r for r in db.list("settings","direct_window",original_window)}
    probe=None
    for k,r in rows:
        require(r.get("project_id")==pid and r.get("basis",{}).get("original_window")==original_window and
                _hot_phase(db,pid,k,owner,prior,r,probe) in {"OBSERVED","OBSERVED_REJECTED"},
                "recovery has a retained unverified call; no new external booking",429)
        if k=="probe" and r["phase"]=="OBSERVED":probe=r
    return len(rows)


def business_receipt(db,t,c,*,previous_ticket):
    s,w,a,m=_target(db,t,c,previous_ticket);q=a["business_successor"]
    require(q and a["exact_candidate"] and q==_business(db,t,s,w,c,m),"no business authority for this seat and ticket",403)
    return dict(schema="DSH_RECOVERY_BUSINESS_CONSENT_V1",consent_ref=fp([MODE,t.pid,a["digest"]]),business_digest=q["digest"],
                previous_ticket=previous_ticket,new_ticket=q["new_ticket"],project_id=t.pid,candidate_digest=m["digest"],recovery_digest=a["digest"])


def _basis(db,t,c,k,kind):
    s,w,a,m=_target(db,t,c,k); n=m["proposed"]
    identity=dict(project_id=t.pid,kind=kind,previous_ticket=k,candidate_digest=m["digest"],session_ref=fp(n["sid"]),
                  recovery_digest=a["digest"],startup_receipt=n["startup_receipt"],original_window=w["digest"])
    if kind=="proposal":
        biz=business_receipt(db,t,c,previous_ticket=k)
        attestation=probe_receipt(db,t,c,previous_ticket=k)
        entry=_staged().proposal_booking(db,t,c,previous_ticket=k);q=a["business_successor"]
        require(entry["new_ticket"]==q["new_ticket"]!=k and entry["actor"]==n["actor"] and fp(entry["packet"])==q["packet_ref"]
            and re.fullmatch("[0-9a-f]{64}",entry["booking_ref"]) and not db.list("planning_records","record_id",q["new_ticket"]),
            "independently authorized business booking required",403)
        identity.update(new_ticket=q["new_ticket"],actor=n["actor"],packet=q["packet_ref"],booking=entry["booking_ref"],
                        business_digest=biz["business_digest"],owner_event=biz["consent_ref"],probe=attestation["proof"])
    return identity,n,w


def _proof(db,pid,kind,basis,stage,values):
    event="DSH_RECOVERY_"+kind.upper()+"_"+stage
    link=fp([MODE,pid,kind,stage,basis,values])
    return event,link,dict(ref=link)


def event_ok(db,pid,kind,basis,stage,values):
    event,ref,payload=_proof(db,pid,kind,basis,stage,values)
    return _event(db,pid,ref,event,payload)


def stamp(db,pid,kind,basis,stage,values):
    event,ref,payload=_proof(db,pid,kind,basis,stage,values);db.event(pid,event,payload,ref)
    return ref


def _start(db,t,c,k,kind,token,new=None):
    require(type(token) is str and len(token)==43,"missing private dispatch token",403)
    with db.transaction():
        locked(db); basis,_,_=_basis(db,t,c,k,kind); rid=_row(t.pid,kind); row=get(db,"settings",rid)
        require(row["basis"]==basis and basis.get("new_ticket")==new and row["phase"]=="ARMED" and secrets.compare_digest(row["dispatch"],fp(token))
                and event_ok(db,t.pid,kind,basis,"RESERVED",{}),"reservation or one-time token changed",403)
        stamp(db,t.pid,kind,basis,"STARTED",{})
        db.update("settings",rid,{"phase":"STARTED","dispatch":None},expected_version=row["version"])
    return True


def probe_started(db,old_team,candidate,*,previous_ticket,dispatch_token):
    return _start(db,old_team,candidate,previous_ticket,"probe",dispatch_token)


def proposal_started(db,old_team,candidate,*,previous_ticket,new_ticket,dispatch_token):
    return _start(db,old_team,candidate,previous_ticket,"proposal",dispatch_token,new_ticket)


def _details(t,sid,reply,kind):
    from . import native_receipt
    driver=native_admission.controller_driver(t); steps=direct.observed_steps(driver,sid,reply)
    require(str(UUID(reply.turn))==reply.turn and reply.usage.ref=="dsh:"+reply.turn
            and native_receipt.bound_usage(driver,sid,reply.turn,reply.usage),"unbound external receipt",403)
    data=dict(provider_ref=reply.usage.ref,usage_steps=[[fp(k),i,o] for k,i,o in steps],reported_usage=ledger(steps,getattr(reply,"reported_token_steps",())),
            input_tokens=reply.usage.input_tokens,output_tokens=reply.usage.output_tokens)
    if kind=="proposal":data["answer_ref"]=fp(reply.answer)
    return data


def _call(db,t,c,k,kind):
    from . import native_bootstrap_meter
    from fastapi import HTTPException
    rid=_row(t.pid,kind)
    with db.transaction():
        locked(db);basis,n,w=_basis(db,t,c,k,kind)
        require(not db.list("settings","setting_id",rid),"one original reservation only; never retry/refill",409)
        stamp(db,t.pid,kind,basis,"RESERVED",{})
        db.insert("settings",dict(setting_id=rid,project_id=t.pid,basis=basis,phase="QUEUED",external_cost_status="PENDING",billed_micros=None))
    def before_send():
        with db.transaction():
            locked(db);current,_,_=_basis(db,t,c,k,kind); row=get(db,"settings",rid)
            require(current==basis==row["basis"] and row["phase"]=="QUEUED","stale or replayed reservation",409)
            token=secrets.token_urlsafe(32)
            db.update("settings",rid,dict(phase="ARMED",dispatch=fp(token)),expected_version=row["version"])
            return token
    args=dict(previous_ticket=k)
    if kind=="proposal":args["new_ticket"]=basis["new_ticket"]
    host=_staged()
    send=host.probe_metered if kind=="probe" else host.propose_metered
    reply=send(db,t,c,**args,before_send=before_send)
    data=_details(t,n["sid"],reply,kind)
    try:
        good=(host.probe_verified if kind=="probe" else host.proposal_verified)(db,t,c,**args,mid=reply.turn) is True
        if kind=="probe":good=good and type(reply.answer) is dict and reply.answer.keys()=={"ready"} and reply.answer["ready"] is True
    except (KeyError,ValueError,RuntimeError,HTTPException):good=False
    with db.transaction():
        locked(db); row=get(db,"settings",rid)
        require(row["phase"]=="STARTED" and row["basis"]==basis and event_ok(db,t.pid,kind,basis,"STARTED",{}),"no original start evidence",403)
        boot=get(db,"settings",native_bootstrap_meter._KEY+t.pid)
        prior=db.list("settings","direct_window",w["digest"])+db.list("settings","bootstrap_grant",boot["stamp"])
        if kind=="proposal":prior.append(get(db,"settings",_probe_key(t)))
        seen={x[0] for x in data["usage_steps"]}
        require(not any(r.get("provider_ref")==data["provider_ref"] or seen.intersection(x[0] for x in r.get("usage_steps",())) for r in prior),
                "native observation already attributed",409)
        phase="OBSERVED" if good else "OBSERVED_REJECTED"
        ref=stamp(db,t.pid,kind,basis,phase,data)
        db.update("settings",rid,dict(phase=phase,proof=ref,**data),expected_version=row["version"])
    require(good,"native tokens observed; unverified result cannot continue",409)
    return reply


def probe(db,old_team,candidate,*,previous_ticket):
    _call(db,old_team,candidate,previous_ticket,"probe")
    return probe_receipt(db,old_team,candidate,previous_ticket=previous_ticket)


def proposal(db,old_team,candidate,*,previous_ticket):
    return _call(db,old_team,candidate,previous_ticket,"proposal")


def source_values(row,kind):
    keys=["provider_ref","usage_steps","reported_usage","input_tokens","output_tokens"]+(["answer_ref"] if kind=="proposal" else [])
    return {k:row[k] for k in keys}


def _receipt(db,t,c,k,kind,reply=None,new=None):
    basis,n,_=_basis(db,t,c,k,kind);r=get(db,"settings",_row(t.pid,kind))
    require(r["basis"]==basis and r["phase"]=="OBSERVED","no complete independently observed return",409)
    data=source_values(r,kind);mid=data["provider_ref"].removeprefix("dsh:")
    require(data["provider_ref"]=="dsh:"+mid and str(UUID(mid))==mid and r["proof"]==_proof(db,t.pid,kind,basis,"OBSERVED",data)[1] and event_ok(db,t.pid,kind,basis,"OBSERVED",data),"invalid original provider reference",403)
    a=_staged()
    if kind=="proposal":
        require(new==basis["new_ticket"] and data==_details(t,n["sid"],reply,kind) and a.proposal_verified(db,t,c,previous_ticket=k,new_ticket=new,mid=mid) is True,"different return or role",403)
    else:require(a.probe_verified(db,t,c,previous_ticket=k,mid=mid) is True,"no confirmed private attestation",403)
    return dict(schema="DSH_PLANNING_RECOVERY_"+kind.upper()+"_V1",**basis,provider_ref=data["provider_ref"],message_id=mid,observed=True,
                proof=r["proof"],external_cost_status="PENDING",billed_micros=None,**({"answer_ref":data["answer_ref"]} if kind=="proposal" else {}))


def probe_receipt(db,old_team,candidate,*,previous_ticket):
    return _receipt(db,old_team,candidate,previous_ticket,"probe")


def proposal_receipt(db,old_team,candidate,*,previous_ticket,new_ticket,reply):
    return _receipt(db,old_team,candidate,previous_ticket,"proposal",reply,new_ticket)
