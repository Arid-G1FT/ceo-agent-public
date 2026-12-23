"""An immutable reviewed *logical* plan and a separately verified new implementation roster.

This stage only discovers what could be approved. Construction or capability registration is not a grant.
Browser fields, credentials from the old roster, copies of the project and unverified declarations are not inputs.
"""
from pathlib import Path
from types import SimpleNamespace
from fastapi import HTTPException
from . import dsh_cold_handoff as hand,dsh_cold_control as cold, native_admission,native_seat_history,native_team,planning
from . import dsh_cold_intent as cold_intent,native_direct_meter as old_meter,local_workbench
from .host_common import fingerprint,get,locked
from .planning import delivery,require,participant
from .dsh_native_team import DshProjectClient
from services.coordinator.core import require_local

def _guard(v,msg):
    require(v,msg,403)

def _origin(db,pid,instance,build):
    """Recover the already verified same physical ordinary writer; never let a forwarded receipt create one."""
    import os
    path=Path(db.path)
    with hand._LOCK:v=hand._LOCAL
    _guard(v and path.is_absolute() and (v[0],v[1],v[2])==(os.getpid(),path,hand.identity(path)) and
           build==local_workbench.RUNNING_BUILD and get(db,'settings',local_workbench.INSTANCE)['instance']==instance,
           'current verified ordinary project writer required')
    ref=hand._load(v[2])
    with db.connect() as q:
        _guard(v[3]==ref['scope'] and hand.verify(q,ref,path,pid,instance,build),'unverified ordinary release')
    _guard(ref['result']=='AWAITING_APPROVAL' and ref['review'] and ref['review_ref'],
           'an accepted independent planning review is required, not a proposal-only or returned handoff')
    return ref

class DshImplementationTeam(native_team.Controller):
    """Workstation-owned access to the actual live seats; no model/billing turn is made by constructing this."""
    seat_verifier=native_admission.DSH
    mode='POST_RECOVERY_IMPLEMENTATION'
    def account_view(self):
        return dict(source='DSH_HOST_CONFIGURED_ROUTE',status='ROUTE_OBSERVED',identity_verified=False,
                    external_cash_status='PENDING')
    def view(self,db):
        state=get(db,'planning_cases',self.pid)
        try:
            src=source(db,self,state)
            return dict(status='CONNECTED',can_connect=False,roles=src['roles'],launch_ref=self.launch_ref,
                        account=self.account_view(),implementation_approved=bool(state['engineering'].get('implementation_generation')))
        except (HTTPException,RuntimeError,KeyError,OSError,ValueError):
            return dict(status='DISCONNECTED',can_connect=False,implementation_approved=False)
    def act(self,*args,**kwargs):
        raise HTTPException(403,'no host login, old team succession or inherited authorization via this entry')

def candidate(db,*,pid,instance,build,bank,baseline=None):
    """Installer retains the actual DSH pipes after cold planning; lost pipes cannot be restored from this API."""
    require_local(db,pid)
    ref=_origin(db,pid,instance,build)
    s=get(db,'planning_cases',pid)
    _guard(s['stage']=='AWAITING_APPROVAL' and not s.get('approval') and not s.get('activation') and
           not s.get('revoked') and not s.get('pending') and
           not s['engineering'].get('implementation_generation') and not db.list('tasks','project_id',pid),
           'only the unimplemented independently accepted project is eligible')
    terms=get(db,'settings',cold.scope_key(pid))['scope']
    ids=tuple(r['sid'] for r in terms['native_roles'])
    _guard(type(bank) is DshProjectClient and bank.pid==pid and tuple(bank._seats)==ids and bank.confirmed() and
           len(ids)==4 and len(set(ids))==4 and not set(ids).intersection(
                r['agent'] for r in native_admission.original_binding(s['engineering'])['roles']),
          'new authenticated private seats required')
    t=DshImplementationTeam(SimpleNamespace(sha='dsh-'+bank._seats[ids[0]].install_pins[1]),
                             pid,build,instance,ids[0],baseline)
    t.client=bank;t.actors=[cold_intent.actor(i) for i in ids];t.direct_external_project_id=pid
    _private(db,t,ref,terms)
    with db.transaction():
        locked(db)
        if not bank.actors:bank.declare(db,dict(zip(ids,cold_intent.ROLES,strict=True)))
        _guard(t.actors==[bank.actors[i] for i in ids],'different native role declarations')
        source(db,t,get(db,'planning_cases',pid))
    return t

def _private(db,team,ref,terms):
    b=team.client;ids=tuple(r['sid'] for r in terms['native_roles'])
    _guard(type(team) is DshImplementationTeam and type(b) is DshProjectClient and b.pid==team.pid and
           not team.closed and b.confirmed() and len(set(team.actors))==4 and len(ids)==4 and
           tuple(b._seats)==ids and team.root==ids[0] and team.actors==[cold_intent.actor(x) for x in ids] and
           tuple(r['role'] for r in terms['native_roles'])==cold_intent.ROLES and
           fingerprint(terms)==ref['scope'] and terms['extra_independent_review']==1 and
           terms['new_tickets'][4:]==[ref['plan'],ref['review']],'different private origin or completed proposal/review')
    for ix,(sid,r) in enumerate(zip(ids,terms['native_roles'],strict=True)):
        observed=get(db,'settings','meter:cold-v2:'+terms['new_tickets'][ix])
        _guard(r['actor']==team.actors[ix] and all(r[k]==v for k,v in b.startup_evidence(sid).items()) and
               observed['phase']=='OBSERVED' and observed['request']['scope']==ref['scope'] and
               observed['request']['actor']==r['actor'] and observed['source']==f"dsh:{sid}:{observed['mid']}" and
               b.probe_verified(sid,observed['mid']),'no admission from this live seat and original metered probe')
    for key,ix in [('plan',0),('review',3)]:
        rec=get(db,'planning_records',ref[key])
        usage=get(db,'settings','meter:cold-v2:'+ref[key])
        _guard(rec['actor']==team.actors[ix] and usage['phase']=='OBSERVED' and
               usage['request']['actor']==rec['actor'] and usage['request']['scope']==ref['scope'] and
               usage['source']==f"dsh:{ids[ix]}:{usage['mid']}",'different plan or independent reviewer')

def source(db,team,state):
    """Exact provider-verified roles and per-task effect boundaries; intentionally no finance dependency or grants."""
    _guard(type(team) is DshImplementationTeam and team.pid==state['project_id'] and not state['revoked'] and
           state['stage'] in {'AWAITING_APPROVAL','APPROVED','ACTIVE'} and not state.get('pending'),
           'only the confirmed original implementation candidate')
    ref=_origin(db,team.pid,team.instance,team.build)
    terms=get(db,'settings',cold.scope_key(team.pid))['scope']
    _private(db,team,ref,terms)
    planning.live(db,state)
    original=delivery.reviewed(db,state)
    _guard(ref['plan']==state['proposal_id'] and ref['review']==state['review'] and
           ref['plan_ref']==fingerprint(original) and state['authorization']==planning.engineering_grant(state),
           'independent plan or its approved original changed')
    previous=native_admission.original_binding(state['engineering'])
    roles=native_seat_history.roles(db,previous,team.actors,driver=native_admission.controller_driver(team))
    _guard(native_admission.DSH.matches_roster(team,[participant(db,k) for k in team.actors]) and
           set(previous['actors']).isdisjoint(team.actors) and not state['engineering'].get('iteration') and
           not state['spec'].get('experts') and len(state['spec']['executors'])==2,'ineligible role layout')
    roles_map=dict(zip(previous['actors'],team.actors,strict=True))
    plan=delivery._verified(db,state,state['decision'],preview=True)
    old=get(db,'settings',ref['held'])
    _guard(old['phase']=='STARTED' and ref['held']==old_meter._row_id(team.pid,terms['original_ticket']),
           'prior original debt must not be transferred')
    logical=[dict(key=t.key,old_receiver=original['assignments'][t.key]['receiver'],
                receiver=roles_map[original['assignments'][t.key]['receiver']],reviewer=team.actors[-1],
                charter=t.charter.model_dump(mode='json'),upstream=list(t.dependencies)) for t in plan.tasks]
    s=dict(project_id=team.pid,instance=team.instance,build=team.build,launch_ref=team.launch_ref,epoch=ref['scope'],
      physical=ref['file'],handoff_event=ref['event'],old_ticket=terms['original_ticket'],old_funding_key=ref['held'],old_funding_ref=fingerprint(old),
      old_charge='UNKNOWN',proposal=state['proposal'],plan_id=ref['plan'],plan_ref=ref['plan_ref'],
      review_id=ref['review'],review_ref=ref['review_ref'],decision=state['decision'],scope=state['engineering']['scope'],
      expires_at=state['spec']['expires_at'],execution_budget=planning.execution_budget(state),logical_tasks=logical,roles=roles)
    return {**s,'source_digest':fingerprint(s)}


def funding():
    try:
        from . import native_execution_funding as v
    except ImportError:
        raise HTTPException(503,'execution funding verifier is not installed; no authorization available') from None
    return v

def offered(db,team,state,pid,build,instance):
    """A read-only offer: real SDK controls, exact accepted originals, and the independent financial terms."""
    from . import native_controls as nc
    _guard((pid,build,instance)==(team.pid,team.build,team.instance) and state['stage']=='AWAITING_APPROVAL'
           and not state.get('approval') and not state.get('activation') and not db.list('tasks','project_id',pid),
           'not a new original-project implementation decision')
    s=source(db,team,state); original=delivery.reviewed(db,state)
    plan=delivery._verified(db,state,state['decision'],preview=True); roles=native_team.rebound(state['spec'],team.actors)
    link=dict(launch_ref=team.launch_ref,instance=instance,build=build,seat_source_v1='dsh')
    assignments={k:dict(original['assignments'][k],receiver=v['receiver']) for v in s['logical_tasks'] for k in [v['key']]}
    people={r['actor']:dict(agent=r['agent'],declaration=r['declaration']) for r in s['roles']}
    controls={}
    for actor in roles['executors']:
        tasks=[t for t in plan.tasks if assignments[t.key]['receiver']==actor and t.charter.require]
        if tasks: controls[actor]=nc.report_channel(state,actor,participant(db,actor),tasks,team,link,roles)
    terms=funding().offer(db,team,state)
    _guard(terms['generation']==s['source_digest'] and terms['purpose']=='EXECUTION_ONLY'
           and terms['digest']==fingerprint({k:v for k,v in terms.items() if k!='digest'}),'funding offer changed')
    shown=dict(instance=instance,build=build,project_id=pid,version=state['version'],project=state['input'],
        scope=s['scope'],proposal=s['proposal'],decision=s['decision'],expires_at=s['expires_at'],budget=s['execution_budget'],
        plan=plan.model_dump(mode='json'),lead=roles['lead'],reviewer=roles['reviewer'],actors=people,
        assignments=assignments,risks=original['risks'],proofs={},blocked=[],notice=planning.NOTICE,
        dispatch={'mode':'EXACT_SIGNED_ORDERS_ONCE','unknown':'STOP_NO_REPLAY','restart':'NO_AUTOMATIC_RESUME'},
        generation=s['source_digest'],source=s,funding=terms,funding_digest=terms['digest'],control_reports=controls)
    if copy:=nc.baseline(state,plan,original['assignments'],team):shown['baseline']=copy
    return {**shown,'digest':fingerprint(shown)}

def current(work):
    try:return _current(work)
    except (KeyError,TypeError,ValueError,IndexError):
        raise HTTPException(403,'malformed implementation generation evidence') from None

def _current(work):
    v=work.get('implementation_generation')
    if not v:return None
    receipt=work.get('receipt') or {}
    s=v['source']; cons=v['offer']
    _guard(v['schema']=='VERIFIED_IMPLEMENTATION_GENERATION_V1' and not (work.keys() & {'execution_link','seat_links'})
           and v['source_digest']==s['source_digest']==fingerprint({k:w for k,w in s.items() if k!='source_digest'})
           and v['digest']==receipt.get('digest')==cons['digest']==fingerprint({k:w for k,w in cons.items() if k!='digest'})
           and cons['source']==s and receipt['generation']==s['source_digest'] and receipt['action']=='approve'
           and receipt['method']=='WINDOWS_HELLO' and receipt['funding_digest']==cons['funding_digest']==cons['funding']['digest']
           and cons['funding']['purpose']=='EXECUTION_ONLY' and v['actors']==[r['actor'] for r in s['roles']]
           and v['roles']==s['roles'] and v['seat_source_v1']=='dsh' and v['launch_ref']==s['launch_ref']
           and all(v[k]==s[k]==receipt[k] for k in ('project_id','instance','build')),'invalid or conflicting implementation receipt')
    return v

def validate(db,state):
    v=current(state['engineering']);s=v['source'];p=state['project_id']
    ref=_origin(db,p,v['instance'],v['build'])
    _guard(ref['scope']==s['epoch'] and ref['plan_ref']==s['plan_ref'] and ref['review_ref']==s['review_ref']
           and state['decision']==state['approval']==s['decision'] and s['proposal']==state['proposal']
           and state['authorization']==planning.engineering_grant(state) and s['scope']==state['engineering']['scope']
           and v['replacement']==fingerprint(native_team.rebound(state['spec'],v['actors']))
           and s['old_funding_ref']==fingerprint(get(db,'settings',ref['held']))
           and all(r['declaration']==fingerprint(participant(db,r['actor'])) for r in s['roles']),
           'changed reviewed implementation or prior debt')
    with db.connect() as q:
        import json
        rows=q.execute("SELECT data FROM events WHERE project_id=? AND json_extract(data,'$.event_type')='PLANNING_APPROVED' AND json_extract(data,'$.payload.receipt')=?",(p,v['digest'])).fetchall()
    _guard(len(rows)==1 and json.loads(rows[0][0])['payload']['decision']==state['decision'],'missing owner grant event')
    return v

def approve(db,team,state,shown,command,consent_sha,on_verified):
    """Called under the normal global owner-presentation lock; no external model calls or requests here."""
    from datetime import datetime
    from packages.contracts.schemas import now
    from . import workbench_owner as owner, workbench_external_funding as ui,governance
    import uuid
    _guard(command.action=='approve' and not command.test_digest and not command.reason and command.choice_id and
           str(uuid.UUID(command.choice_id))==command.choice_id and command.digest==shown['digest'],'choose this exact accepted implementation')
    key='workbench:implementation-click:'+fingerprint(command.choice_id)
    ui._present(db,team,key,fingerprint([team.pid,team.instance,team.build,shown['digest']]))
    try:
        owner.verify_owner(db,shown,command,consent_sha)
        with db.transaction():
            locked(db);state=get(db,'planning_cases',team.pid)
            _guard(shown==offered(db,team,state,team.pid,team.build,team.instance),'scope changed during owner confirmation')
            prepared=funding().prepare_activation(db,team,state,terms=shown['funding'],owner_digest=command.digest)
            receipt={k:shown[k] for k in ('digest','instance','project_id','build','version','proposal','scope','decision',
                    'expires_at','generation','funding_digest','control_reports')}
            receipt.update(stage='ACTIVE',action='approve',method='WINDOWS_HELLO',verified_at=now().isoformat(),proofs={})
            if 'baseline' in shown:receipt['baseline']=shown['baseline']
            for actor,report in shown['control_reports'].items():
                proof=governance.attest(db,actor,report['verified'],datetime.fromisoformat(shown['expires_at']),team.build)
                receipt['proofs'][actor]=fingerprint(proof)
            src=shown['source']; work=state['engineering']
            work['implementation_generation']=dict(schema='VERIFIED_IMPLEMENTATION_GENERATION_V1',source=src,
                source_digest=src['source_digest'],offer=shown,digest=shown['digest'],seat_source_v1='dsh',actors=team.actors,
                roles=src['roles'],replacement=fingerprint(native_team.rebound(state['spec'],team.actors)),
                launch_ref=team.launch_ref,build=team.build,instance=team.instance,project_id=team.pid)
            work['receipt']=receipt
            state.update(stage='APPROVED',approval=shown['decision'])
            planning.persist(db,state,'PLANNING_APPROVED',decision=shown['decision'],receipt=shown['digest'])
            delivery.activate(db,team.pid,shown['decision'])
            active=get(db,'planning_cases',team.pid)
            funding().activate(db,team,active,terms=shown['funding'],receipt=receipt,prepared=prepared)
            if on_verified:on_verified()
            return receipt
    finally:
        ui._finished(db,team,key)


def advance_authorized(db,team,*,while_open=lambda:True):
    """Private runtime only; no injectable response/seat, no paid call until exact owner-authorized workorders exist.
    Fence the scheduler persistently before making any ordinary next-step call. Abandoned runs never restart."""
    from . import native_planning
    from packages.contracts.schemas import new_id
    s=native_planning.verify(db,team);v=validate(db,s)
    grant=v['offer']
    _guard(grant.get('dispatch')=={'mode':'EXACT_SIGNED_ORDERS_ONCE','unknown':'STOP_NO_REPLAY','restart':'NO_AUTOMATIC_RESUME'}
        and s['stage']=='ACTIVE' and s['approval']==grant['decision'] and not s.get('revoked'),
        'automated dispatch was not included in this implementation consent')
    name='owner:implementation-run:'+v['digest']
    with db.transaction():
        locked(db);_guard(not db.list('settings','setting_id',name),'dispatcher already attempted; no replay')
        db.insert('settings',dict(setting_id=name,project_id=team.pid,receipt=v['digest'],status='STARTED',turns=0))
    end='STOPPED_NO_REPLAY'; turns=0
    try:
        for _ in range(grant['funding']['limits']['logical_turns']):
            if not while_open():break
            before=get(db,'planning_cases',team.pid); ledger=before['engineering'].get('execution',[])
            if get(db,'projects',team.pid)['status']=='COMPLETED':end='COMPLETED';break
            with native_team.serialized(team):
                native_planning.command(team,{'op':'next'})
            after=get(db,'planning_cases',team.pid); rows=after['engineering'].get('execution',[])
            if not (len(rows)==len(ledger)+1 and rows[-1]['status']=='APPLIED' and rows[-1].get('usage',{}).get('status')=='OBSERVED'):
                break
            turns+=1
            if get(db,'projects',team.pid)['status']=='COMPLETED':end='COMPLETED';break
    finally:
        with db.transaction():
            locked(db)
            old=get(db,'settings',name)
            db.put('settings',{**old,'status':end,'turns':turns},expected_version=old['version'])
            db.event(team.pid,'IMPLEMENTATION_DISPATCH_ENDED',dict(receipt=v['digest'],status=end,observed_turns=turns),new_id())
    return dict(status=end,turns=turns)
