"""Combined source conformance: genuine ordinary HTTP/state/SDK adapter APIs, no real owner or model charges."""
from pathlib import Path
import json
from uuid import uuid4
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.control_plane import native_implementation_generation as gen, local_workbench as wb, native_planning
from services.control_plane import dsh_native_team as sdk,workbench_owner,native_receipt
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_native_implementation_generation import recovered,controlled,offered,held
from tests.addendum.test_native_execution import submit
import pytest


@pytest.mark.parametrize('fault',['none','missing_terminal'])
def test_real_workbench_one_signed_implementation_runs_bounded_same_project(recovered,monkeypatch,tmp_path,fault):
    c,db,fixture,reference,old=recovered
    team=gen.candidate(db,bank=c.bank,pid=c.project,instance=c.prior.pins.instance,build=c.build)
    prior=db.get('settings',reference['held']);consents=[]; events=[]
    def owner(db,show,command,sha):
        assert show['generation'] and show['funding']['purpose']=='EXECUTION_ONLY' and show['dispatch']['unknown']=='STOP_NO_REPLAY'
        consents.append(show['digest'])
    monkeypatch.setattr(workbench_owner,'verify_owner',owner)
    path=tmp_path/'dist-test';(path/'assets').mkdir(parents=True);(path/'index.html').write_text('<html><head></head><body></body></html>')
    app=FastAPI();wb.install(app,path,c.build,team.instance,'1'*64,native=team)
    url='/api/v1/workbench/projects/'+team.pid
    headers={'X-Workbench-Window':str(uuid4()),'Origin':'http://127.0.0.1:12347'}
    client=TestClient(app,base_url='http://127.0.0.1:12347')
    view=client.get(url,headers=headers);assert view.status_code==200,view.text
    shown=view.json()['approval']; assert shown['funding']['external_cost_status']=='PENDING'
    cmd=dict(action='approve',digest=shown['digest'],choice_id=str(uuid4()))
    assert not db.list('tasks') and len(fixture['sends'])==6 and consents==[]
    with pytest.raises(Exception):gen.advance_authorized(db,team)
    r=client.post(url+'/owner',json=cmd,headers=headers);assert r.status_code==200,r.text
    assert client.post(url+'/owner',json=cmd,headers=headers).status_code==200 and consents==[shown['digest']]
    orders=db.list('tasks','project_id',c.project);assert len(orders)==2 and not db.list('attempts')
    names=tuple(c.bank._seats)
    script=[(1,{'action':'claim','start':True}),(1,submit('plan')),
        (3,{'action':'review','conclusion':'PASSED','reason':'Reviewed actual manager artifact'}),
        (2,{'action':'claim','start':True}),(2,{'action':'files','write':[{'path':'site/index.html','content':'<p>fixture content</p>'}]}),
        (2,submit('site')),(3,{'action':'review','conclusion':'PASSED','reason':'Verified scoped file and original'})]
    attempted=[]
    def send(sid,pkt,*,sdk_output_tokens,before_send):
        before_send();attempted.append(sid)
        if fault=='missing_terminal': raise TimeoutError('synthetic closed transport; no usable terminal')
        idx=len(events);role,answer=script[idx];assert names.index(sid)==role
        if idx==2:assert 'original-plan' in str(pkt) and 'record' in pkt
        if idx==3:assert 'original-plan' in str(pkt)
        if idx==6:assert 'site/index.html' in str(pkt) and 'original-site' in str(pkt)
        seat=c.bank._seats[sid];mid=str(uuid4());seat._last_mid=mid;seat._last_turn=idx+10
        before_send.on_prompt_ack(sid,mid)
        step=f'{sid}:{idx+10}:1'; events.append((sid,mid,answer['action']))
        return sdk.DshReply(mid,answer,ImportedUsage(ref='dsh:'+mid,source_ref=f'dsh:{sid}:{mid}',status='OBSERVED',
            input_tokens=3,output_tokens=4),native_usage_steps=((step,3,4),),reported_token_steps=((step,3,4,17,6,4),))
    monkeypatch.setattr(c.bank,'_send',send)
    if fault=='missing_terminal':
        try:
            blocked=gen.advance_authorized(db,team)
            assert blocked=={'status':'STOPPED_NO_REPLAY','turns':0}
        except (TimeoutError, __import__('fastapi').HTTPException):pass
        with pytest.raises(Exception):gen.advance_authorized(db,team)
        assert len(attempted)==1 and len(consents)==1 and not db.list('attempts')
        assert db.get('settings',reference['held'])==prior
        unsettled=[r for r in db.list('settings','project_id',c.project) if r.get('direct_window')==shown['funding_digest']]
        assert len(unsettled)==1 and unsettled[0]['phase']=='STARTED' and unsettled[0]['billed_micros'] is None
        assert not unsettled[0].get('provider_ref')
        read=client.get(url,headers=headers).json()['implementation']
        assert read['execution_cost']['original_unsettled']==read['execution_cost']['new_started_unsettled']==1
        assert read['signed_run']['status']=='STOPPED_NO_REPLAY'
        return
    run=gen.advance_authorized(db,team)
    assert run==dict(status='COMPLETED',turns=7),(run,events,db.get('planning_cases',c.project)['engineering']['execution'])
    with pytest.raises(Exception):gen.advance_authorized(db,team)
    assert len(events)==7 and len(set(row[1] for row in events))==7
    assert len(db.list('reviews'))==len(db.list('attempts'))==2 and db.get('projects',c.project)['status']=='COMPLETED'
    assert db.get('settings',reference['held'])==prior and len(consents)==1
    assert (tmp_path/'workspaces'/c.project/'site'/'index.html').read_text()=='<p>fixture content</p>'
    done=client.get(url,headers=headers);assert done.status_code==200 and done.json()['stage']=='ACTIVE'
    cost=done.json()['implementation']['execution_cost']
    assert cost['observed']==7 and cost['observed_provider_subtotal']==7*17 and cost['billed_micros'] is None
    assert cost['original_unsettled']==1 and cost['new_started_unsettled']==0
    state=db.get('planning_cases',c.project)
    for t in db.list('tasks','project_id',c.project):
        a=db.get('attempts',t['attempt_ids'][0]);review=db.get('reviews',a['review_id'])
        assert a['capability_id']!=team.actors[-1] and review['conclusion']=='PASSED'
        assert native_receipt.execution_channel(state['engineering'],t['task_id'])['actors']==team.actors
        visible=client.get(url+'?verify_order='+t['task_id'],headers=headers).json()['board']['receipt_trail']
        assert visible['owner_acceptance']['status']=='UNVERIFIED' and visible['approval']['status']=='RECORDED'
        trail=visible['orders'][0];assert trail['first_gap'] is None and trail['steps']['independent_review']['status']=='RECORDED',trail
    finance=[v for v in db.list('settings','project_id',c.project) if v.get('direct_window')==shown['funding_digest']]
    assert len(finance)==7 and all(x['phase']=='OBSERVED' and x['billed_micros'] is None for x in finance)
