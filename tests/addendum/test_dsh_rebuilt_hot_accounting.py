"""Original SQLite owner/ledger/control plane; private host and Windows owner prompts are synthetic."""
from types import SimpleNamespace
from uuid import uuid4
import asyncio
import pytest
from fastapi import HTTPException
from services.control_plane import dsh_native_team as sdk, native_direct_meter as direct, native_planning, native_planning_recovery_meter as hot
from services.control_plane import dsh_historical_accounting as hist, workbench_external_funding as external
from services.control_plane.dsh_reported_tokens import ledger, host_counts, detail
from services.control_plane.host_common import fingerprint as fp
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_dsh_cross_component import _setup
from tests.addendum.test_dsh_disconnected_workbench import service,get_project


def result(sid,turn,answer,total=None):
    mid=str(uuid4());step=(f"{sid}:{turn}:0",4,7)
    return sdk.DshReply(mid,answer,ImportedUsage(ref="dsh:"+mid,source_ref=f"dsh:{sid}:{mid}",status="OBSERVED",
        input_tokens=4,output_tokens=7),native_usage_steps=(step,),reported_token_steps=() if total is None else ((*step,total,2,total-11),))


def test_host_reported_components_are_not_inferred_or_double_counted():
    raw=dict(inputTokens=3,outputTokens=553,cacheReadTokens=1628,cacheWriteTokens=3679,totalTokens=5863)
    data=host_counts(raw);step=("seat:2:1",3,553)
    report=ledger((step,),(detail(step[0],data),))
    assert report["reported_total"]==5863 and report["steps"][0]["cache_read"]==1628
    raw.pop("totalTokens"); assert ledger((step,),(detail(step[0],host_counts(raw)),))["reported_total"] is None
    raw["totalTokens"]=True;assert host_counts(raw) is None
    raw.update(inputTokens=4,outputTokens=7,totalTokens=11,cacheReadTokens=3,cacheWriteTokens=0)
    other=("seat:3:1",4,7);assert ledger((other,),(detail(other[0],host_counts(raw)),))["reported_total"]==11
    with pytest.raises(HTTPException):ledger((step,),(detail(other[0],host_counts(raw)),))


@pytest.fixture
def scenario(lab,monkeypatch,tmp_path):
    db,t,bank,ids,seats=_setup(lab,monkeypatch,tmp_path,"recover-synthetic-proposal")
    from tests.addendum.test_dsh_interruption import make
    from services.control_plane.dsh_sdk_pipe import DshUnavailable
    loop=asyncio.new_event_loop()
    offline=loop.run_until_complete(make("eof",ids[0]))
    # An actual local child/pipe is staged ahead of the first mock enrollment;
    # it is not an OpenAI model session or a late swap for a failed live operator.
    seats[0]._pipe=offline._pipe
    prompts=[]; sends=[]; env=SimpleNamespace(db=db,t=t,bank=bank,prompts=prompts,sends=sends,mp=monkeypatch)
    monkeypatch.setattr(hot.windows_consent,"_confirm",lambda *args:prompts.append(args[2]))
    monkeypatch.setattr(hot.windows_consent,"available",lambda *a:True)
    def transport(sid,packet,*,sdk_output_tokens,before_send):
        seat=seats[ids.index(sid)]
        if packet.get("kind")=="PROPOSE" and getattr(env,"instrumented",True):
            sends.append(sid);seat._last_seq=28
            return loop.run_until_complete(seat.propose(packet,timeout=8,before_send=before_send))
        before_send();sends.append(sid)
        if packet.get("purpose"):ans={"ready":True}
        elif packet["kind"]=="BASELINE":ans=dict(summary="fixture",mechanisms=["analysis"],rationale="fixture",evidence=["sample"],risks=["ambiguous"])
        elif packet["kind"]=="TRIAGE":ans=dict(reason="SKIP",question="fixture",rationale="baseline adequate",evidence=["sample"],invites=[])
        else:raise TimeoutError("fixture: original PROPOSE, no native return")
        seat._last_turn=(seat._last_turn or 0)+1
        r=result(sid,seat._last_turn,ans);seat._confirmed=True;seat._last_mid=r.turn
        return r
    monkeypatch.setattr(bank,"_send",transport)
    t.act(db,SimpleNamespace(action="succeed",digest=t.view(db)["digest"]),"synthetic")
    offer=external.view(db,t,db.get("planning_cases",t.pid))
    external.accept(db,t,digest=offer["digest"],choice_id=uuid4(),window=str(uuid4()),consent_sha="synthetic")
    def interrupt():
        for _ in range(2):assert native_planning.command(t,{"op":"next"})["accepted"]
        with pytest.raises((TimeoutError,DshUnavailable)):native_planning.command(t,{"op":"next"})
        env.key=db.get("planning_cases",t.pid)["pending"]
        env.old=db.get("settings",direct._row_id(t.pid,env.key))
    env.interrupt=interrupt
    try:yield env
    finally:
        loop.run_until_complete(offline.close());loop.close()


def staged(x):
    db,t,mp,key=x.db,x.t,x.mp,x.key
    hold=x.old;s=db.get("planning_cases",t.pid);w=db.get("settings",direct._OWNER+t.pid)["terms"]
    receipt=hot.native_dsh_interruption.inspect(db,t.pid,key)
    d=receipt["diagnostic"]
    assert d["failure_class"]=="STDOUT_EOF" and d["native_seq"]==33 and d["matched_user_message"]
    assert receipt["old_outcome"]=="UNKNOWN" and d["observation_ref"]==t.client.recovery_fence(t.root,hold["packet"])["observation_ref"]
    s,w=hot._window(db,t); prior=hot._fenced(db,t,s,w,key)
    sid=str(uuid4()); actor=fp(dict(harness="dsh",agent_id=sid,provider_session_id=sid));gov=s["engineering"]["initial_roster"]
    r=w["seats"][0]["profile"]
    before=dict(actor=t.actors[0],sid=t.root,startup_receipt=d["startup_ref"],exit_observed=True)
    target=dict(actor=actor,sid=sid,startup_receipt="a"*64,executable=r["executable"],archive=r["archive"],overlay="e"*64,api_origin=w["api_origin"],
         provider=w["provider"],model=w["model"],effort=w["reasoning"],sdk_output_tokens=w["limits"]["sdk_requested_output_max"])
    m=dict(schema="DSH_INITIAL_LEAD_SUCCESSOR_V1",mode="SAME_OPERATOR",project_id=t.pid,instance=t.instance,build=t.build,launch_ref=t.launch_ref,
       revision=s["version"],original_authorization=s["authorization"],old_initial_digest=gov["digest"],previous_ticket=key,
       frozen_scope=hot._scope(s),retained_roster=fp(gov["roles"][1:]),original_fence=fp(prior),previous=before,proposed=target)
    packet={"kind":"PROPOSE","rights":["read_materials","submit_planning_reply"]}; newid=str(uuid4())
    q=dict(schema="DSH_ONE_READONLY_PROPOSAL_V1",project_id=t.pid,revision=s["version"],previous_ticket=key,new_ticket=newid,role="lead",
       proposed_actor=actor,candidate_digest=fp(m),original_authorization=s["authorization"],scope=hot._scope(s),packet_ref=fp(packet),
       materials_ref=fp(["sample"]),expires_at=w["limits"]["expires_at"],action="ONE_NEW_READONLY_PROPOSE",no_files=True,no_publish=True,
       no_execution=True,no_general_seat=True,retain_old_hold=True)
    c=object(); mids={};ctrl=SimpleNamespace(drop="",reject="",sends=[])
    def transport(kind,before_send,kwargs):
        prev=kwargs["previous_ticket"]; dispatch=before_send()
        if ctrl.drop==kind+"-before":raise TimeoutError("not at send boundary")
        extra=dict(new_ticket=newid) if kind=="proposal" else {}
        start=hot.proposal_started if kind=="proposal" else hot.probe_started
        assert start(db,t,c,previous_ticket=prev,dispatch_token=dispatch,**extra) is True
        with pytest.raises(HTTPException):start(db,t,c,previous_ticket=prev,dispatch_token=dispatch,**extra)
        ctrl.sends.append(kind)
        if ctrl.drop==kind:raise TimeoutError("no terminal")
        n=result(sid,1 if kind=="probe" else 2,{"ready":True} if kind=="probe" else {"summary":"isolated"},55 if kind=="probe" else 111)
        mids[kind]=n.turn
        return n
    a=SimpleNamespace(manifest=lambda *a,**k:{**m,"digest":fp(m)},business_offer=lambda *a,**k:{**q,"digest":fp(q)},
        proposal_booking=lambda *a,**k:dict(new_ticket=newid,actor=actor,packet=packet,booking_ref=fp([newid,actor,packet])),
        probe_metered=lambda *a,before_send,**k:transport("probe",before_send,k),propose_metered=lambda *a,before_send,**k:transport("proposal",before_send,k),
        probe_verified=lambda *a,mid,**k:mid==mids.get("probe") and ctrl.reject!="probe",
        proposal_verified=lambda *a,mid,**k:mid==mids.get("proposal") and ctrl.reject!="proposal")
    mp.setattr(hot,"_staged",lambda:a)
    return c,ctrl,newid


def approve(x,**args):
    a=hot.preview(x.db,x.t,**args)
    hot.approve(x.db,x.t,digest=a["digest"],consent_sha="fixture",choice_id=str(uuid4()),**args)
    return a


def snapshot(db):
    with db.connect() as con: events=con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    return events,db.list("settings"),db.list("planning_cases"),db.list("tasks")


def test_future_finance_only_does_not_offer_later_business_or_replace_owner(scenario):
    x=scenario; a=approve(x);x.interrupt(); c,_,_=staged(x);count=len(x.prompts)
    orig=snapshot(x.db)
    with pytest.raises(HTTPException) as err:hot.preview(x.db,x.t,previous_ticket=x.key,candidate=c,include_business=True)
    assert err.value.status_code==409 and len(x.prompts)==count and orig==snapshot(x.db)
    assert hot.read_owner(x.db,x.t.pid)==a
    with pytest.raises(HTTPException):hot.business_receipt(x.db,x.t,c,previous_ticket=x.key)


@pytest.mark.parametrize("outcome",["complete","missing-owner","missing-observation","interrupted","before-send"])
def test_provenance_and_actual_same_db_http_restart(scenario,tmp_path,outcome):
    x=scenario;x.interrupt(); db,t=x.db,x.t; orig=x.old;key=x.key
    with pytest.raises(HTTPException):hot.preview(db,t,previous_ticket=key,candidate=object())
    c,ctrl,newid=staged(x); opts=dict(previous_ticket=key,candidate=c,include_business=True)
    decision=approve(x,**opts); assert approve(x,**opts)==decision and len(x.prompts)==3
    with pytest.raises(HTTPException):hot.proposal(db,t,c,previous_ticket=key)
    proof=hot.probe(db,t,c,previous_ticket=key); assert proof["external_cost_status"]=="PENDING"
    if outcome in ("interrupted","before-send"):
        ctrl.drop="proposal" if outcome=="interrupted" else "proposal-before"
        with pytest.raises(TimeoutError):hot.proposal(db,t,c,previous_ticket=key)
    else:
        r=hot.proposal(db,t,c,previous_ticket=key)
        receipt=hot.proposal_receipt(db,t,c,previous_ticket=key,new_ticket=newid,reply=r);assert receipt["billed_micros"] is None
        if outcome!="complete":
            event=(db.get("settings",hot._PREFIX+t.pid)["stamp"] if outcome=="missing-owner" else receipt["proof"])
            with db.connect() as con:con.execute("DELETE FROM events WHERE project_id=? AND event_id=?",(t.pid,event))
    with pytest.raises(HTTPException):hot.probe(db,t,c,previous_ticket=key)
    assert db.get("settings",direct._row_id(t.pid,key))==orig and not db.list("tasks")
    r=hist.project_report(db,t.pid); assert r and r["billed_micros"] is None and r["all_turns_total"] is None
    known,raw,unresolved,before,returned={"complete":(166,None,1,0,0),"missing-owner":(None,166,1,0,2),
          "missing-observation":(55,111,1,0,1),"interrupted":(55,None,2,0,0),"before-send":(55,None,1,1,0)}[outcome]
    assert (r["observed_complete_turn_total"],r["unverified_recovery_reported_subtotal"],r["unresolved_turns"],r["recovery_reservations_before_send"],
        r["unverified_recovery_returned_turns"])==(known,raw,unresolved,before,returned)
    assert r["started_unsettled_recovery_turns"]==(1 if outcome=="interrupted" else 0)
    if outcome=="complete":
        assert hot.occupied_slots(db,t.pid,orig["direct_window"])==2
    else:
        with pytest.raises(HTTPException):hot.occupied_slots(db,t.pid,orig["direct_window"])
    dist=tmp_path/"dist";(dist/"assets").mkdir(parents=True);(dist/"index.html").write_text("<head></head>")
    x.mp.setattr(x.bank,"live",lambda:False)
    original=snapshot(db)
    for live in (t,None):
        with service(dist,t.build,t.instance,live) as url:
            body=get_project(url,t.pid)["native"];assert body["status"]=="DISCONNECTED"
            held=body["external_window"];assert held["status"]=="UNSETTLED" and held["host_token_report"]==r
    assert original==snapshot(db) and len(x.prompts)==3


def test_preinstrumentation_does_not_create_a_fence_or_offer_recovery(scenario):
    x=scenario;x.instrumented=False;x.interrupt();db,t=x.db,x.t
    old=snapshot(db)
    assert hot.native_dsh_interruption.inspect(db,t.pid,x.key)["diagnostic"] is None
    with pytest.raises(HTTPException,match="observation"):hot.preview(db,t,previous_ticket=x.key,candidate=object())
    assert snapshot(db)==old and len(x.prompts)==2


def test_stale_or_cross_project_candidate_never_displays_or_submits(scenario):
    x=scenario;x.interrupt();c,ctrl,_=staged(x)
    db,t=x.db,x.t;opts=dict(previous_ticket=x.key,candidate=c,include_business=True)
    adapter=hot._staged(); orig=adapter.manifest; grant=hot.preview(db,t,**opts); num=len(x.prompts)
    def changed(*args,**kwargs):
        m=dict(orig(*args,**kwargs));m.pop("digest");m["project_id"]=str(uuid4());return {**m,"digest":fp(m)}
    x.mp.setattr(adapter,"manifest",changed)
    with pytest.raises(HTTPException,match="unbound"):hot.approve(db,t,**opts,digest=grant["digest"],consent_sha="synthetic",choice_id=str(uuid4()))
    assert len(x.prompts)==num and not ctrl.sends and not db.list("settings","setting_id",hot._PREFIX+t.pid)
    x.mp.setattr(adapter,"manifest",orig)
    x.mp.setattr(t.client,"recovery_fence",lambda *a:None)
    with pytest.raises(HTTPException):hot.approve(db,t,**opts,digest=grant["digest"],consent_sha="synthetic",choice_id=str(uuid4()))
    assert len(x.prompts)==num and not ctrl.sends


def test_wrong_or_rejected_native_receipt_cannot_authorize_work(scenario):
    x=scenario;x.interrupt();c,ctrl,_=staged(x);db,t=x.db,x.t
    approve(x,previous_ticket=x.key,candidate=c,include_business=True)
    ctrl.reject="probe"
    with pytest.raises(HTTPException,match="unverified result"):hot.probe(db,t,c,previous_ticket=x.key)
    assert db.get("settings",hot._probe_key(t))["phase"]=="OBSERVED_REJECTED"
    with pytest.raises(HTTPException):hot.proposal(db,t,c,previous_ticket=x.key)
    assert ctrl.sends==["probe"] and hist.project_report(db,t.pid)["observed_complete_turn_total"]==55
    assert db.get("settings",direct._row_id(t.pid,x.key))==x.old and not db.list("tasks")


def test_incomplete_provider_components_do_not_qualify_a_historical_subtotal():
    s=[("x:1:0",4,7)]
    detail=ledger(tuple(s),(("x:1:0",4,7,55,None,None),))
    row=dict(reported_usage=detail,usage_steps=[[fp(s[0][0]),4,7]])
    assert hist._native_total(row)==55
    detail["reported_total"]=60
    assert hist._native_total(row) is None
    detail["reported_total"]=55;row["usage_steps"][0][0]=fp("different step")
    assert hist._native_total(row) is None
