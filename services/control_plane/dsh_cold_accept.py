"""Accept bounded fresh planning evidence; hand the ordinary writer back without granting implementation."""
from copy import deepcopy
from packages.contracts.schemas import now
from . import dsh_cold_control as ctl,dsh_cold_scope as safe,dsh_cold_handoff as transfer
from . import native_direct_meter as direct,planning
from .dsh_cold_intent import actor
from .host_common import fingerprint,get,locked,reject_secret
from .planning import delivery
from .planning.contracts import Proposal,Review

def _src(c,i,rep):
    row=ctl.row(c,i);sid=c.ids[0 if i==4 else 3]
    safe.check(row and row['phase']=='OBSERVED' and row['request']['actor']==actor(sid) and rep is not None and
        row['mid']==rep.turn==c.bank._seats[sid]._last_mid and row['source']==rep.usage.source_ref==f'dsh:{sid}:{rep.turn}'
        and row['usage']==rep.usage.model_dump() and row['response']==fingerprint(rep.answer),
        'an observed result from the exact original private seat is required')
    return fingerprint([c.digest,c.tickets[i],row['request'],row['source'],row['steps'],row['step_counts'],row['response']])

def held_stamp(db,s,call):
    """Default stays closed for all ordinary unknowns. Only this exact original debt may be omitted as evidence."""
    e=s.get('engineering',{}).get('cold_held_original')
    safe.check(isinstance(e,dict),'unresolved planning call; no recovery proof')
    value={k:v for k,v in e.items() if k!='stamp'}
    old=get(db,'settings',direct._row_id(s['project_id'],call['ticket']))
    safe.check(e['stamp']==fingerprint(value) and value['project']==s['project_id'] and value['old']==call['ticket'] and
        value['old_ref']==fingerprint(call) and value['held']==fingerprint(old) and old['phase']=='STARTED' and
        call.get('receipt') is None and call['kind']=='PROPOSE' and old['actor']==call['actor']==value['old_actor'] and
        value['new_actor']!=value['old_actor'] and value['new']!=value['old'] and
        ctl._record(db,s['project_id'],e['stamp'],'COLD_ORIGINAL_NEVER_SETTLED',value),'held original source changed')
    return [call['ticket'],call['actor'],'NOT_EVIDENCE_UNKNOWN_COST',e['stamp']]

def _call(c,s,i,kind,pkt,rep,out):
    rid=c.tickets[i];who=actor(c.ids[0 if i==4 else 3]);u=rep.usage.model_dump();lim=s['spec']['budget']
    counted=u['input_tokens']+u['output_tokens'];b=s['budget'];old=s['calls'][2]
    safe.check(counted<=lim['max_call_tokens'] and b['requests']+1<=lim['requests'] and
           b['tokens']+b['reserved']+b.get('unmeasured_reserved',0)+counted<=lim['tokens'],'original business budget exceeded')
    if i==4:
        safe.check(b['reserved']==old['reserved_tokens'],'different original debt reservation')
        b['unmeasured_reserved']=b.get('unmeasured_reserved',0)+old['reserved_tokens'];b['reserved']=0
    b.update(requests=b['requests']+1,tokens=b['tokens']+counted)
    s['calls'].append(dict(ticket=rid,key='cold-v2:'+rid,kind=kind,actor=who,input_hash=fingerprint(pkt),
        reserved_at=ctl.row(c,i)['created_at'],reserved_tokens=lim['max_call_tokens'],settled_at=now().isoformat(),usage=u,
        digest=fingerprint([who,rid,u,False,rep.answer]),receipt=dict(ticket=rid,stage=out,outcome='ACCEPTED',accepted=True,notice=planning.NOTICE),
        external_cost='PENDING'))
    return counted

def record_proposal(c,rep):
    with c.db.transaction():
        locked(c.db);ctl.approved(c)
        evidence=_src(c,4,rep);reject_secret(rep.answer);v=Proposal.model_validate(rep.answer).model_dump(mode='json')
        s=get(c.db,'planning_cases',c.project);old=s['calls'][-1];rid=c.tickets[4];who=actor(c.ids[0])
        safe.check(v['evidence'] and set(v['evidence'])<={m['id'] for m in c.packet['materials']},'unapproved evidence')
        delivery._read_plan(c.db,s,v)
        held=dict(project=c.project,old=c.old,new=rid,old_actor=old['actor'],old_ref=fingerprint(old),
            held=fingerprint(get(c.db,'settings',direct._row_id(c.project,c.old))),new_actor=who,scope=c.digest,
            new_evidence=evidence,external_cost='UNKNOWN')
        stamp=fingerprint(held);c.db.event(c.project,'COLD_ORIGINAL_NEVER_SETTLED',held,stamp)
        s['engineering']['cold_held_original']={**held,'stamp':stamp}
        n=_call(c,s,4,'PROPOSE',c.packet,rep,'REVIEW_PLAN')
        c.db.insert('planning_records',dict(record_id=rid,project_id=c.project,actor=who,kind='PROPOSE',
                 answer=v,stamp=fingerprint(v),native_source=evidence))
        s.update(stage='REVIEW_PLAN',pending=None,proposal_id=rid,proposal=delivery._digest(c.db,s,rid,v))
        planning.persist(c.db,s,'PLANNING_SETTLED',ticket=rid,outcome='ACCEPTED',kind='PROPOSE',tokens=n,
                         original_cost='UNKNOWN',external_cost='PENDING')
        if c.review:
            pkt=_review_source(c)
            bind=dict(scope=c.digest,plan=rid,review=c.tickets[5],case_ref=fingerprint(get(c.db,'planning_cases',c.project)),
                      packet=fingerprint(pkt),author=who,reviewer=actor(c.ids[3]),original=fingerprint(v))
            c.db.event(c.project,'COLD_EXACT_INDEPENDENT_REVIEW_BOUND',bind,fingerprint([c.digest,'bound',bind]))
        else:
            _publish_terminal(c)
    return rid

def _review_source(c):
    ctl.approved(c,original_phase=False);s=get(c.db,'planning_cases',c.project)
    safe.check(c.review and s['stage']=='REVIEW_PLAN' and not s['pending'] and not s['revoked'] and
        len(s['calls'])==4 and s['proposal_id']==c.tickets[4] and not c.db.list('tasks','project_id',c.project) and
        not c.db.list('attempts','project_id',c.project) and c.bank.confirmed() and
        all(c.bank.probe_verified(sid,ctl.row(c,i)['mid']) for i,sid in enumerate(c.ids)), 'no eligible independent review')
    original=delivery.checked(c.db,s);plan=get(c.db,'planning_records',c.tickets[4]);q=ctl.row(c,4)
    safe.check(s['calls'][-1]['actor']==plan['actor']==actor(c.ids[0]) and plan['stamp']==fingerprint(original) and
        q['request']['actor']==plan['actor'] and q['phase']=='OBSERVED' and q['source']==f"dsh:{c.ids[0]}:{q['mid']}" and
        q['mid']==c.bank._seats[c.ids[0]]._last_mid and not any(x['actor']==actor(c.ids[3]) for x in s['calls']),
        'wrong source or reviewer not independent')
    role,_,instruction,ctx=delivery.work(c.db,s)
    safe.check(role==s['spec']['reviewer'] and not planning.root_request(s,{'kind':'REVIEW_PLAN','actor':role}) and
               ctx['original']==original,'different original reviewer material')
    return dict(kind="REVIEW_PLAN",ticket=c.tickets[5],project=c.project,actor=actor(c.ids[3]),
        rights=['read_originals','submit_one_review'],instruction=instruction,scope=s['engineering']['scope'],
        limits=s['spec']['execution_budget'],tools=s['spec']['execution_tools'],materials=planning.sources(s,role),
        source=dict(ticket=c.tickets[4],author=plan['actor'],native=plan['native_source'],original=original,proposal=s['proposal']),
        context=ctx,output={"review":Review.model_json_schema(),"inspection":{"task":"existing task key","criterion":"verbatim criterion",
              "material":"approved evidence ID","assessment":"independent finding"}},no_implementation=True)

def review_packet(c):
    pkt=_review_source(c);s=get(c.db,'planning_cases',c.project)
    bind=dict(scope=c.digest,plan=c.tickets[4],review=c.tickets[5],case_ref=fingerprint(s),packet=fingerprint(pkt),
        author=actor(c.ids[0]),reviewer=actor(c.ids[3]),original=fingerprint(pkt['source']['original']))
    safe.check(ctl._record(c.db,c.project,fingerprint([c.digest,'bound',bind]),'COLD_EXACT_INDEPENDENT_REVIEW_BOUND',bind),
               'missing approval to review this exact original')
    return pkt

def record_review(c,rep):
    with c.db.transaction():
        locked(c.db); pkt=review_packet(c); proof=_src(c,5,rep); rid=c.tickets[5]
        reject_secret(rep.answer)
        safe.check(isinstance(rep.answer,dict) and set(rep.answer)=={'review','inspection'},'source-grounded inspection required')
        v=Review.model_validate(rep.answer["review"]).model_dump(mode='json');i=rep.answer['inspection']
        p=pkt['source']['original']['plan'];tasks={x['key']:x for x in p['tasks']};nodes={x['key']:x for x in p['nodes']}
        safe.check(type(i) is dict and set(i)=={'task','criterion','material','assessment'} and i['task'] in tasks and
           i['criterion'] in nodes[tasks[i['task']]['node']]['acceptance'] and i['material'] in v['evidence'] and
           i['material'] in {m['id'] for m in pkt['materials']} and isinstance(i['assessment'],str) and
           8<=len(i['assessment'].strip())<=2000 and v['proposal']==pkt['source']['proposal'],'unverifiable or wrong proposal inspection')
        s=get(c.db,'planning_cases',c.project);test=deepcopy(s);who=actor(c.ids[3])
        # Check against the original authorized reviewer material and policy. No historical role/grant is overwritten.
        test['spec']['reviewer']=who;delivery.advance(c.db,test,dict(ticket=rid,actor=who,kind='REVIEW_PLAN'),v)
        safe.check(test['stage'] in {'AWAITING_APPROVAL','PROPOSE'},'unexpected review result')
        n=_call(c,s,5,'REVIEW_PLAN',pkt,rep,test['stage'])
        c.db.insert('planning_records',dict(record_id=rid,project_id=c.project,actor=who,kind='REVIEW_PLAN',
                  answer=v,stamp=fingerprint(v),inspection=i,native_source=proof))
        for k in ('stage','history','review','return_reason','decision'):
            if k in test:s[k]=test[k]
        planning.persist(c.db,s,'PLANNING_SETTLED',ticket=rid,outcome='ACCEPTED',verdict=v['verdict'],kind='REVIEW_PLAN',
                         tokens=n,external_cost='PENDING')
        c.db.event(c.project,'COLD_INDEPENDENT_REVIEW_CLOSED',dict(review=rid,proposal=c.tickets[4],native_receipt=proof,
                     verdict=v['verdict'],implementation_approved=False),fingerprint([c.digest,'review-closed',proof]))
        _publish_terminal(c)
    return v['verdict']

def _publish_terminal(c):
    """Only a fully closed planning decision may produce the OS-protected standard-workbench capability."""
    db=c.db
    with db.transaction():
        locked(db);ctl.approved(c,original_phase=False)
        s=get(db,'planning_cases',c.project);v=delivery.checked(db,s);out=s['stage'];plan=c.tickets[4]
        safe.check(not s['revoked'] and not s['pending'] and not s.get('approval') and not s.get('activation') and
             s['proposal_id']==plan and not db.list('tasks','project_id',c.project) and
             ((not c.review and out=='REVIEW_PLAN') or (c.review and out in {'AWAITING_APPROVAL','PROPOSE'})),
             'paid plan/independent close is incomplete or a different authorization exists')
        if out=='AWAITING_APPROVAL':delivery.reviewed(db,s)
        rev=c.tickets[5] if c.review else None
        review=get(db,'planning_records',rev)['stamp'] if rev else None
        value=dict(schema='DEDICATED_NORMAL_WRITER_V1',project=c.project,instance=c.prior.pins.instance,build=c.build,
           scope=c.digest,file=list(core_id(c.path)),origin=c.terms['source'],plan=plan,plan_ref=fingerprint(v),result=out,
           held=direct._row_id(c.project,c.old),review=rev,review_ref=review,retirement=ctl._retired_id(c))
        value['proof']=fingerprint([c.project,c.digest,plan,value['plan_ref'],out,value['held'],rev,review])
        value['event']=fingerprint(['cold-normal-handoff-v1',dict(value)])
        db.event(c.project,'COLD_NORMAL_WRITER_HANDOFF',value,value['event'])
        # Verify against actual trusted originals/events before publishing. Subsequent reads re-check every field.
        transfer.verify(db._local.db,value,c.path,c.project,c.prior.pins.instance,c.build)
        transfer._publish(value)
        db.update('settings',ctl.scope_key(c.project),{'phase':'ORDINARY_HANDOFF_READY'})
    return dict(stage=out,project=c.project,implementation_approved=False,can_publish=False,old_cost="UNKNOWN")

def core_id(path):return safe.identity(path)

def handoff(c):
    """Close the private writer only after both protected transfer and original terminal events committed."""
    db=c.db
    with db.transaction():
        locked(db)
        row=get(db,'settings',ctl.scope_key(c.project))
        safe.check(row['phase']=='ORDINARY_HANDOFF_READY' and row['scope']==c.terms,
                   'no accepted terminal result to release')
        from .native_receipt import _events
        payloads=[e['payload'] for e in _events(db,c.project)
                  if e['event_type']=='COLD_NORMAL_WRITER_HANDOFF' and e['payload']['scope']==c.digest]
        safe.check(len(payloads)==1,'ambiguous ordinary writer release')
        receipt=payloads[0]
        transfer.verify(db._local.db,receipt,c.path,c.project,c.prior.pins.instance,c.build)
    db.source.close()
    return dict(stage=receipt['result'],project=c.project,implementation_approved=False,
                can_publish=False,old_cost='UNKNOWN')
