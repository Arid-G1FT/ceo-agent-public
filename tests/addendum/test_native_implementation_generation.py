"""V2.1 source only: real project/SQLite/receipt projections, simulated provider and Windows UI/subprocesses."""
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from services.control_plane import dsh_cold_accept as accept,dsh_cold_control as ctrl,dsh_cold_intent as ci
from services.control_plane import dsh_cold_handoff as hand,dsh_cold_scope as safe,owner_return
from services.control_plane import native_implementation_generation as gen,native_planning,workbench_owner
from services.control_plane.store import Store
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held,approve
from tests.addendum.test_cold_rebuilt_closure import harness

@pytest.fixture
def recovered(controlled,monkeypatch):
    c0,old,t,state,opts=controlled
    c=ci.Intent(c0.prior,c0.bank,include_review=True,**opts)
    who=[];monkeypatch.setattr(hand,'_publish',who.append)
    harness(c,old,t,state,'ACCEPT')
    model=state['answer']
    def scoped_plan(packet):
        out=model(packet)
        if packet['kind']=='PROPOSE':
            node=next(x for x in out['plan']['nodes'] if x['key']=='w')
            node['budget']['requests']=3  # signed before independent review; file op gets its own turn
        return out
    state['answer']=scoped_plan
    approve(c)
    for i in range(4):ctrl.paid(c,i)
    assert accept.record_proposal(c,ctrl.paid(c,4))
    assert accept.record_review(c,ctrl.paid(c,5))=='ACCEPT'
    assert accept.handoff(c)['stage']=='AWAITING_APPROVAL'
    monkeypatch.setattr(hand,'os',SimpleNamespace(name='nt',getpid=__import__('os').getpid))
    monkeypatch.setattr(owner_return,'windows_interactive_file_owner',lambda *a,**kw:True)
    monkeypatch.setattr(hand,'_load',lambda ident:who[0])
    monkeypatch.setattr(hand,'_own_process_slot',lambda path:nullcontext())
    with hand.normal_writer(c.path,c.prior.pins.instance,c.build,c.project):
        db=Store(c.path)
        yield c,db,state,who[0],t

def test_private_roster_source_does_not_approve_or_claim(recovered):
    c,db,f,ref,old=recovered
    kw=dict(pid=c.project,instance=c.prior.pins.instance,build=c.build)
    candidate=gen.candidate(db,bank=c.bank,**kw)
    state=db.get('planning_cases',c.project)
    source=gen.source(db,candidate,state)
    assert source['old_charge']=='UNKNOWN' and source['old_funding_key']==ref['held']
    assert source['plan_id']==ref['plan'] and source['review_id']==ref['review'] and len(source['roles'])==4
    assert [v['receiver'] for v in source['logical_tasks']]==candidate.actors[1:3]
    assert all(v['reviewer']==candidate.actors[3] and v['old_receiver']!=v['receiver'] for v in source['logical_tasks'])
    assert source==gen.source(db,candidate,state)
    with pytest.raises(HTTPException):native_planning.verify(db,candidate)
    assert not db.list('tasks') and not db.list('attempts') and not state.get('approval') and len(f['sends'])==6
    assert db.get('settings',ref['held'])['phase']=='STARTED'

def test_other_bank_or_release_is_not_candidate(recovered):
    c,db,f,ref,old=recovered
    kw=dict(pid=c.project,instance=c.prior.pins.instance,build=c.build)
    for bank in (old.client,SimpleNamespace(pid=c.project)):
        with pytest.raises((HTTPException,safe.Ineligible)):gen.candidate(db,bank=bank,**kw)
    with pytest.raises((HTTPException,safe.Ineligible)):
        gen.candidate(db,bank=c.bank,**{**kw,'instance':str(uuid4())})
    assert not db.list('tasks') and not db.list('attempts') and len(f['sends'])==6
    with pytest.raises(HTTPException):workbench_owner.preview(db,c.project,c.build,c.prior.pins.instance,native=old)

@pytest.fixture
def source_offer(recovered,monkeypatch):
    from services.control_plane.host_common import fingerprint as fp
    from services.control_plane import native_receipt
    c,db,f,ref,old=recovered
    team=gen.candidate(db,bank=c.bank,pid=c.project,instance=c.prior.pins.instance,build=c.build)
    calls=[]; fees=[]
    # Isolate business verification from a separate funding implementation; the combined suite instead loads real funding.
    def offer(db,team,state):
        src=gen.source(db,team,state)
        v=dict(purpose='EXECUTION_ONLY',generation=src['source_digest'],route=['fixture'],notice='fixture',
            limits=dict(logical_turns=1,sdk_requested_output_max=64,expires_at=src['expires_at']))
        return {**v,'digest':fp(v)}
    module=SimpleNamespace(offer=offer,prepare_activation=lambda *a,**kw:object(),activate=lambda db,team,state,**kw:fees.append((state,kw)))
    monkeypatch.setattr(gen,'funding',lambda:module)
    monkeypatch.setattr(workbench_owner,'verify_owner',lambda *a:calls.append(a[1]))
    return c,db,f,ref,team,calls,fees,module


def submit_show(db,team):
    return workbench_owner.preview(db,team.pid,team.build,team.instance,native=team)

def submit_consent(db,team,cmd):
    return workbench_owner.decide(db,team.pid,team.build,team.instance,cmd,native=team)

def test_signed_business_projection_uses_standard_issuance(source_offer):
    from services.control_plane import native_reconnect,native_receipt,planning
    c,db,f,ref,team,calls,fees,module=source_offer
    prior=db.get('planning_cases',team.pid)
    o=submit_show(db,team)
    assert not o['blocked'] and o['funding']['purpose']=='EXECUTION_ONLY' and not db.list('tasks')
    cmd=workbench_owner.Action(action='approve',choice_id=str(uuid4()),digest=o['digest'])
    with pytest.raises(HTTPException):submit_consent(db,team,cmd.model_copy(update={'digest':'stale'}))
    assert calls==[] and fees==[]
    owner=submit_consent(db,team,cmd)
    assert owner['funding_digest']==o['funding_digest'] and len(calls)==len(fees)==1
    assert submit_consent(db,team,cmd)==owner and len(calls)==1
    s=native_planning.verify(db,team)
    assert s['spec']==prior['spec'] and s['authorization']==prior['authorization'] and s['stage']=='ACTIVE'
    assert s['engineering']['initial_roster']==prior['engineering']['initial_roster'] and len(s['bindings'])==len(o['plan']['tasks'])==2
    for tid,b in s['bindings'].items():
        t=db.get('tasks',tid)
        assert t['project_id']==team.pid and b['handoff']['receiver'] in team.actors[1:3]
        assert planning.delivery.authority(db,t,b['handoff']['receiver'])==b
        with pytest.raises(HTTPException):planning.delivery.authority(db,t,prior['spec']['executors'][0])
        assert native_receipt.execution_channel(s['engineering'],tid)['actors']==team.actors
    assert db.get('settings',ref['held'])['phase']=='STARTED' and not db.list('attempts')

def test_cancelled_old_click_and_failed_finance_leave_no_orders(source_offer,monkeypatch):
    c,db,f,ref,team,calls,fees,module=source_offer
    o=submit_show(db,team)
    cmd=workbench_owner.Action(action='approve',choice_id=str(uuid4()),digest=o['digest'])
    def no(*a):
        calls.append('cancel')
        raise HTTPException(403,'synthetic cancellation')
    monkeypatch.setattr(workbench_owner,'verify_owner',no)
    with pytest.raises(HTTPException):submit_consent(db,team,cmd)
    with pytest.raises(HTTPException):submit_consent(db,team,cmd)
    assert calls==['cancel']
    monkeypatch.setattr(workbench_owner,'verify_owner',lambda *a:calls.append('approve'))
    def decline(*a,**kw):raise HTTPException(403,'synthetic rejected finance')
    monkeypatch.setattr(module,'activate',decline)
    with pytest.raises(HTTPException):submit_consent(db,team,cmd.model_copy(update={'choice_id':str(uuid4())}))
    assert calls==['cancel','approve'] and not db.list('tasks') and not db.list('attempts')
    assert not db.get('planning_cases',team.pid).get('approval') and not fees

def test_incomplete_generation_is_not_a_native_grant():
    for bad in ({'source':{}},{'actors':[]},{'source':None,'offer':{}}):
        with pytest.raises(HTTPException) as err:gen.current({'implementation_generation':bad})
        assert err.value.status_code==403
