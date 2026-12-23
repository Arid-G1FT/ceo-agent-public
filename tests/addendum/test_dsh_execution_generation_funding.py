"""Synthetic service-only seams for source, Windows owner, private SDK and cold writer function.
The SQLite funding/booking/events, task stamps, account gates, transaction rollback and late receipt are real.
The companion G1/G2 integration uses the real source/ordinary owner and handoff modules too.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from services.control_plane import native_direct_meter as meter,native_execution_funding as fund
from services.control_plane import native_admission,native_dsh_interruption as interrupt,native_team
from services.control_plane.codex_session import Reply
from services.control_plane.host_common import fingerprint as fp,locked
from services.control_plane.planning import delivery
from services.control_plane.planning.contracts import ImportedUsage
from services.control_plane.store import Store


@dataclass(frozen=True)
class Receipt(Reply):
    native_usage_steps: tuple=()
    reported_token_steps: tuple=()


@pytest.fixture
def setup(tmp_path,monkeypatch):
    db=Store(tmp_path/"alpha.sqlite"); pid=str(uuid4()); ids=[str(uuid4()) for _ in range(4)]
    clock=[now()];monkeypatch.setattr(fund,"now",lambda:clock[0])
    epoch=[fp("epoch")];original=db.connect
    @contextmanager
    def connected():
        with original() as q:
            q.create_function("ceo_current_private_writer_v1",0,lambda:epoch[0]);yield q
    monkeypatch.setattr(db,"connect",connected)
    with db.connect() as q:
        q.execute("CREATE TABLE ceo_verified_cold_epoch (epoch TEXT)")
        q.execute("INSERT INTO ceo_verified_cold_epoch VALUES (?)",(epoch[0],))
    actors=[]; claims=[]
    for sid in ids:
        d=dict(identity=dict(harness="dsh",agent_id=sid,provider_session_id=sid),model=meter.ROUTE[1])
        a=fp(d["identity"]);actors.append(a);claims.append(d)
        db.insert("host_capabilities",dict(capability_id=a,declaration=d))
    pins=dict(executable="a"*64,archive="b"*64,overlay="c"*64,api_origin="https://api.openai.com",model_tools=[])
    bank=SimpleNamespace(pid=pid,actors=dict(zip(ids,actors)),funding_route=lambda sid:meter.ROUTE,sdk_output_limit=lambda sid:512,
                         control_evidence=lambda sid:dict(pins,seat=sid,project=pid),_latest_usage={},
                         _seats={sid:SimpleNamespace(startup_receipt=fp("startup"+sid)) for sid in ids})
    team=SimpleNamespace(pid=pid,build="b",instance="i",launch_ref="l",client=bank,actors=actors,seat_verifier=native_admission.DSH,
                         direct_external_project_id=pid)
    monkeypatch.setattr(native_admission.DSH,"confirmed",lambda team:True)
    scope="local text only"; end=(clock[0]+timedelta(days=2)).isoformat();spec=dict(executors=actors[1:3],experts=[],expires_at=end)
    work=dict(scope=scope);s=db.insert("planning_cases",dict(project_id=pid,engineering=work,spec=spec,proposal="proposal",decision="dec",
            authorization="auth",stage="AWAITING_APPROVAL",revoked=False,holds={},bindings={}))
    roles=[dict(role=r,actor=a,agent=sid,model=meter.ROUTE[1],declaration=fp(d))
           for r,a,sid,d in zip(native_team.role_names(spec),actors,ids,claims,strict=True)]
    oldterms=dict(mode=meter.MODE,project_id=pid);oldterms["digest"]=fp(oldterms);ow=fp([meter.MODE,pid,oldterms["digest"]])
    db.insert("settings",dict(setting_id=meter._OWNER+pid,terms=oldterms,stamp=ow))
    db.event(pid,"NATIVE_EXTERNAL_WINDOW_APPROVED",dict(digest=oldterms["digest"],method="WINDOWS_HELLO"),ow)
    old=db.insert("settings",dict(setting_id=meter._row_id(pid,"old"),project_id=pid,key="old",kind="planning",actor="prior",
                     direct_window=oldterms["digest"],phase="STARTED",billed_micros=None,cost_status="PENDING"))
    charter=dict(tools=["text"]);taskdef=dict(key="alpha",title="a",description="Build one card",dependencies=[],charter=charter)
    plan=db.insert("planning_records",dict(record_id="plan",project_id=pid,answer=dict(plan=dict(tasks=[taskdef]))))
    review=db.insert("planning_records",dict(record_id="review",project_id=pid,created_at=clock[0].isoformat(),answer=dict(verdict="ACCEPT")))
    stat=db.path.stat()
    src=dict(project_id=pid,build=team.build,instance=team.instance,launch_ref=team.launch_ref,roles=roles,
             physical=[stat.st_dev,stat.st_ino],epoch=epoch[0],scope=scope,old_funding_key=old["setting_id"],old_ticket="old",
             old_funding_ref=fp(old),old_charge="UNKNOWN",decision=s["decision"],proposal=s["proposal"],plan_id="plan",
             plan_ref=fp(plan["answer"]),review_ref=fp(review["answer"]),review_id="review",expires_at=end,
             execution_budget=dict(requests=3,tokens=3000),logical_tasks=[dict(key="alpha",old_receiver="prior",
             receiver=actors[2],reviewer=actors[3],charter=charter,upstream=[])])
    monkeypatch.setattr(fund,"_business_source", lambda db,team,state: {**src,"source_digest":fp(src)})
    # Isolated source seam only: the real business offer and mission projection are covered by G2/G3.
    from services.control_plane.planning import delegation
    monkeypatch.setattr(delegation,"branches",lambda state:[])
    # Other reservation/phase/actor checks run unchanged.
    monkeypatch.setattr(delivery,"authority",lambda db,task,receiver: None)
    def state():return db.get("planning_cases",pid)
    return SimpleNamespace(db=db,team=team,ids=ids,epoch=epoch,src=src,clock=clock,state=state,old=old,actors=actors)


def action(x,*,modify=None,skip_prepare=False,record_event=True):
    d=x.db; pid=x.team.pid; s=x.state(); term=fund.offer(d,x.team,s); digest=fp(["native_owner",term]); tid=str(uuid4())
    with d.transaction():
        locked(d)
        prepared=None if skip_prepare else fund.prepare_activation(d,x.team,s,terms=term,owner_digest=digest)
        rc=dict(digest=digest,method="WINDOWS_HELLO",action="approve",verified_at=x.clock[0].isoformat(),
                generation=term["generation"],funding_digest=term["digest"],**{k:term[k] for k in ("project_id","instance","build","scope","proposal","decision")})
        if record_event:d.event(pid,"PLANNING_APPROVED",dict(decision=s["decision"],receipt=digest),str(uuid4()))
        p=term['logical_tasks'][0]
        d.insert("responsibility_contracts",dict(contract_id="contract",node_id="node",budget_limit=dict(requests=2,tokens=1000)))
        h=dict(receiver=p["receiver"],decision=s["decision"],directions=[],version=1)
        task=d.insert("tasks",dict(task_id=tid,title="a",description="Build one card",project_id=pid,dependencies=[],node_id="node",
            charter_spec=p["charter"],status="READY",attempt_ids=[]))
        s["bindings"]={tid:dict(stamp=delivery.task_stamp(d,task,h),handoff=h,version=1)}
        s["engineering"].update(implementation_generation=dict(source=fund._business_source(d,x.team,s)),receipt=rc,execution=[])
        s.update(stage="ACTIVE",approval=s["decision"],activation=dict(decision=s["decision"],tasks=[task]))
        if modify:modify(s,rc)
        s=d.put("planning_cases",s,expected_version=s["version"])
        fund.activate(d,x.team,s,terms=term,receipt=rc,prepared=prepared)
    return tid,term


def book(x,tid,*,actor=None,key="k",kind="execution",attempt=None):
    d=x.db;t=x.team;msg={"work":key};actor=actor or x.actors[2]
    sid=x.ids[x.actors.index(actor)]
    with d.transaction():
        locked(d);s=x.state()
        s["engineering"]["execution"].append(dict(key=key,actor=actor,status="RESERVED",prompt=fp(msg),task=tid,attempt=attempt))
        d.put("planning_cases",s,expected_version=s["version"])
        meter.reserve(d,t,actor,sid,msg,key,kind)
    return msg


def run(x,msg,*,sid=None,key="k",fault=None):
    d=x.db;t=x.team;sid=sid or x.ids[2];mid=str(uuid4());old=x.old
    def send(actual,packet,*,sdk_output_tokens,before_send):
        assert sdk_output_tokens==512 and actual==sid
        before_send();r=d.get("settings",meter._row_id(t.pid,key))
        assert r["phase"]=="STARTED"
        if fault=="interrupt":raise meter.TurnFailure(None)
        steps=((sid+":1:0",3,4),)
        payload=ImportedUsage(ref="dsh:"+mid,status="OBSERVED",source_ref=f"dsh:{sid}:{mid}",input_tokens=3,output_tokens=4)
        if fault!="no_ack":
            d.update("settings",r["setting_id"],dict(native_prompt_ref=fp(mid)),expected_version=r["version"])
        if fault=="late":x.clock[0]+=timedelta(hours=12)
        if fault=="wrong_return":t.client._latest_usage.clear()
        else:t.client._latest_usage[sid]=(interrupt.booking_ref(r),fp(packet),t.client._seats[sid].startup_receipt,fp(mid),3,4,1)
        if fault=="cold_duplicate":d.insert("settings",dict(setting_id="meter:cold-v2:other",request=dict(project=t.pid),phase="OBSERVED",
                                                usage={"ref":payload.ref},mid=mid,steps=[fp(steps[0][0])]))
        return Receipt(mid,{},payload,native_usage_steps=steps,reported_token_steps=((steps[0][0],3,4,17,6,4),))
    t.client.turn_metered=send
    try:return meter.turn(d,t,key,sid,msg)
    finally:assert d.get("settings",old["setting_id"])==old


def test_offer_no_write_and_single_generation_no_refill(setup):
    x=setup;d=x.db;t=x.team;s=x.state();base=len(d.list("settings"))
    assert fund.offer(d,t,s)==fund.offer(d,t,s) and len(d.list("settings"))==base
    with pytest.raises(HTTPException),d.transaction():meter.reserve(d,t,x.actors[2],x.ids[2],{},'no','execution')
    tid,terms=action(x)
    assert len(d.list("settings"))==base+1 and len(d.list("tasks"))==1 and terms["original_held"]==fp(x.old)
    assert not terms["external_spend_limit"] and terms["purpose"]=="EXECUTION_ONLY"
    with pytest.raises(HTTPException):fund.offer(d,t,x.state())
    msg=book(x,tid);r=run(x,msg); row=d.get("settings",meter._row_id(t.pid,"k"))
    assert row["phase"]=="OBSERVED" and row["provider_ref"]==r.usage.ref and row["reported_usage"]["reported_total"]==17
    assert not row["returned_after_expiry"] and row["billed_micros"] is None and row["execution_source"]["order"]==tid


@pytest.mark.parametrize("fault",["preauth","missing_event","wrong_receipt","wrong_generation","wrong_receiver","wrong_task","wrong_plan"])
def test_no_backfill_or_partial_activation(setup,fault):
    x=setup;d=x.db
    def change(s,rc):
        if fault=="wrong_receipt":rc["method"]="CHAT"
        if fault=="wrong_generation":rc["generation"]="stale"
        if fault=="wrong_receiver":next(iter(s["bindings"].values()))["handoff"]["receiver"]=x.actors[1]
        if fault=="wrong_task":s["activation"]["tasks"].append(dict(s["activation"]["tasks"][0]))
        if fault=="wrong_plan":
            task=s["activation"]["tasks"][0];d.update("tasks",task["task_id"],dict(description="different materials"))
    with pytest.raises(HTTPException):
        action(x,skip_prepare=fault=="preauth",record_event=fault!="missing_event",modify=change)
    assert d.list("tasks")==[] and d.get("settings",x.old["setting_id"])==x.old and x.state()["stage"]=="AWAITING_APPROVAL"


@pytest.mark.parametrize("fault",["unknown_task","self_review","planning","false_lease","changed_writer","changed_source","old_grant_event","missing_new_grant","other_debt","expired","foreign_project"])
def test_refuse_reserve_on_scope_or_accounting_mismatch(setup,fault):
    x=setup;d=x.db;tid,t=action(x); actor=x.actors[2];kind="execution";attempt=None
    if fault=="unknown_task":tid=None
    if fault=="self_review":actor=x.actors[3]
    if fault=="planning":kind="planning"
    if fault=="false_lease":attempt="expired"
    if fault=="changed_writer":x.epoch[0]="newwriter"
    if fault=="changed_source":x.src["scope"]="expanded"
    if fault=="old_grant_event" or fault=="missing_new_grant":
        ev="NATIVE_EXTERNAL_WINDOW_APPROVED" if fault=="old_grant_event" else fund._EVENT
        with d.connect() as q:q.execute("DELETE FROM events WHERE json_extract(data,'$.event_type')=?",(ev,))
    if fault=="other_debt":
        d.insert("settings",dict(setting_id=meter._row_id(x.team.pid,"other"),key="other",project_id=x.team.pid,
                                  direct_window=x.old["direct_window"],phase="STARTED"))
    if fault=="expired":x.clock[0]+=timedelta(hours=9)
    if fault=="foreign_project":x.src["project_id"]="other"
    with pytest.raises((HTTPException,ValueError)):book(x,tid,actor=actor,kind=kind,attempt=attempt)
    assert x.state()["engineering"]["execution"]==[] and d.get("settings",x.old["setting_id"])==x.old


@pytest.mark.parametrize("fault",["interrupt","late","no_ack","wrong_return","cold_duplicate"])
def test_prior_and_new_uncertainty_never_replayed(setup,fault):
    x=setup;d=x.db;tid,t=action(x);msg=book(x,tid)
    with pytest.raises(HTTPException):run(x,msg,fault=fault)
    r=d.get("settings",meter._row_id(x.team.pid,"k"))
    if fault=="late":
        assert r["phase"]=="OBSERVED" and r["returned_after_expiry"] and r["reported_usage"]["reported_total"]==17
    else:assert r["phase"]=="STARTED" and "provider_ref" not in r
    assert r["billed_micros"] is None
    with pytest.raises(HTTPException):book(x,tid,key="new")


def test_cannot_reuse_recent_consent_in_later_transaction(setup):
    x=setup;d=x.db;t=x.team;s=x.state(); terms=fund.offer(d,t,s)
    with d.transaction():
        locked(d)
        previous=fund.prepare_activation(d,t,s,terms=terms,owner_digest=fp(["native_owner",terms]))
    with pytest.raises(HTTPException),d.transaction():
        locked(d)
        fund.activate(d,t,s,terms=terms,receipt={},prepared=previous)
    assert not d.list("tasks") and d.get("settings",x.old["setting_id"])==x.old


@pytest.mark.parametrize("phase",["too_early","wrong_seat","stale_project","stale_writer","tampered_source"])
def test_same_original_dispatch_gates(setup,phase):
    x=setup;d=x.db;tid,t=action(x);sid=x.ids[2];msg=book(x,tid)
    if phase=="too_early":x.clock[0]-=timedelta(hours=1)
    if phase=="wrong_seat":sid=x.ids[1]
    if phase=="stale_project":d.put("planning_cases",x.state(),expected_version=x.state()["version"])
    if phase=="stale_writer":x.epoch[0]="retired"
    if phase=="tampered_source":
        r=d.get("settings",meter._row_id(x.team.pid,"k"))
        d.update("settings",r["setting_id"],dict(execution_source={**r["execution_source"],"attempt":"later"}))
    with pytest.raises(HTTPException):meter.start_for_transport(d,x.team,"k",sid,msg)
    assert d.get("settings",meter._row_id(x.team.pid,"k"))["phase"]=="QUEUED"
    assert d.get("settings",x.old["setting_id"])==x.old


@pytest.mark.parametrize("fault",["deleted","rewritten_phase","missing_event","foreign_source","okay"])
def test_deletion_or_partial_records_never_refill_or_understate_report(setup,fault):
    x=setup;d=x.db;t=x.team;tid,terms=action(x);msg=book(x,tid);run(x,msg)
    rid=meter._row_id(t.pid,"k")
    with d.connect() as q:
        if fault=="deleted":q.execute("DELETE FROM settings WHERE id=?",(rid,))
        if fault=="rewritten_phase":q.execute("UPDATE settings SET data=json_set(data,'$.phase','NEVER_SENT') WHERE id=?",(rid,))
        if fault=="missing_event":q.execute("DELETE FROM events WHERE json_extract(data,'$.event_type')='NATIVE_EXECUTION_GENERATION_OBSERVED'")
        if fault=="foreign_source":q.execute("UPDATE settings SET data=json_set(data,'$.reported_usage.reported_total',999) WHERE id=?",(rid,))
    before=[d.list("settings"),x.state()]
    evidence=fund.readback(d,t.pid)
    assert before==[d.list("settings"),x.state()] and d.get("settings",x.old["setting_id"])==x.old
    if fault=="okay":
        assert evidence["status"]=="VERIFIED_SUBLEDGER" and evidence["observed_provider_subtotal"]==17
        assert evidence["original_unsettled"]==1 and evidence["new_started_unsettled"]==0 and evidence["billed_micros"] is None
    else:
        assert evidence["status"]=="UNVERIFIED_SUBLEDGER" and evidence["observed_provider_subtotal"] is None
        with pytest.raises(HTTPException):book(x,tid,key="refill")


def test_unresolved_lanes_separated_and_no_external_price(setup):
    x=setup;d=x.db;t=x.team;tid,terms=action(x);msg=book(x,tid)
    with pytest.raises(HTTPException):run(x,msg,fault="interrupt")
    from services.control_plane.dsh_historical_accounting import project_report
    r=project_report(d,t.pid)
    assert r["unresolved_turns"]==1 and r["all_turns_total"] is None
    g=r["execution_generation"]
    assert (g["original_unsettled"],g["new_started_unsettled"],g["observed_provider_subtotal"],g["billed_micros"])==(1,1,None,None)


@pytest.mark.parametrize("case",["new_hold","returned","approved_only","just_event","just_accounting"])
def test_missing_signed_window_does_not_erase_execution_history(setup,case):
    from services.control_plane.dsh_historical_accounting import project_report
    x=setup;d=x.db;t=x.team;tid,terms=action(x)
    if case in {"new_hold","returned","just_accounting"}:
        packet=book(x,tid)
        if case=="new_hold":
            with pytest.raises(HTTPException):run(x,packet,fault="interrupt")
        else:run(x,packet)
    with d.connect() as q:
        q.execute("DELETE FROM settings WHERE id=?",(fund._PREFIX+t.pid,))
        if case in {"just_accounting","just_event"}:
            q.execute("UPDATE planning_cases SET data=json_remove(data,'$.engineering.implementation_generation','$.engineering.receipt') WHERE id=?",(t.pid,))
        if case in {"just_accounting","approved_only"}:
            q.execute("DELETE FROM events WHERE project_id=? AND json_extract(data,'$.event_type') LIKE 'NATIVE_EXECUTION_%'",(t.pid,))
    before=[d.list("settings"),x.state(),d.list("tasks")]
    view=project_report(d,t.pid)
    assert view["unresolved_turns"]==1 and view["all_turns_total"] is None
    assert view["execution_generation"]=={"status":"UNVERIFIED_SUBLEDGER","scope":"EXECUTION_ONLY",
            "observed_provider_subtotal":None,"external_cost_status":"PENDING","billed_micros":None}
    assert fund.readback(d,"other-project") is None
    assert [d.list("settings"),x.state(),d.list("tasks")]==before
    with pytest.raises(HTTPException):book(x,tid,key="not-new-authority")
    assert d.get("settings",x.old["setting_id"])==x.old


def test_ordinary_approval_or_foreign_traces_do_not_imply_generation(setup):
    x=setup;t=x.team;d=x.db
    d.event(t.pid,"PLANNING_APPROVED",dict(decision="ordinary"),str(uuid4()))
    d.event("other-project",fund._EVENT,{},str(uuid4()))
    assert fund.readback(d,t.pid) is None
