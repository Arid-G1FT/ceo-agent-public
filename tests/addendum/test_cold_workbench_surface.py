"""Actual HTTP, confirmed project data and SQLite; native owner, provider and process retirement stand-ins."""
from fastapi.testclient import TestClient
from services.control_plane import dsh_cold_panel as ui,dsh_cold_intent as ci,dsh_cold_handoff as hand
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held
from tests.addendum.test_cold_rebuilt_closure import harness
import pytest

@pytest.fixture
def page(controlled,monkeypatch):
    c,db,t,sv,opts=controlled
    long=ci.Intent(c.prior,c.bank,include_review=True,**opts)
    p=ui.Panel(c,long,'a'*64,17111);wins=[];monkeypatch.setattr(hand,'_publish',wins.append)
    harness(c,db,t,sv,'ACCEPT')
    with TestClient(ui.application(p),base_url=p.origin) as client:
        yield p,client,{'X-Owner-View':p.window,'Origin':p.origin},db,t,sv,wins

@pytest.mark.parametrize('extra,result',[(False,'REVIEW_PLAN'),(True,'AWAITING_APPROVAL')])
def test_use_exact_native_choice_once(page,extra,result):
    p,http,h,db,t,state,wins=page
    html=http.get('/');assert html.status_code==200
    assert 'Windows Hello' in html.text and 'checked="checked"' not in html.text
    assert 'no-store' in html.headers['Cache-Control'] and p.window not in html.text
    choices=http.get('/decision',headers=h).json()['choices']
    assert [c['extra_independent_review'] for c in choices]==[0,1]
    assert all(c['project']==t.pid and c['original_charge']=='UNKNOWN' for c in choices)
    assert not state['sends'] and state['consents']==0
    command=dict(digest=choices[int(extra)]['digest'],independent_review=extra)
    assert http.post('/decision',headers=h,json=command).status_code==200
    p.thread.join(12)
    assert not p.thread.is_alive()
    view=http.get('/decision',headers=h).json()
    assert view['stage']=='CLOSED_PLANNING_ONLY' and view['result']==result
    assert len(wins)==state['consents']==1 and len(state['sends'])==5+int(extra) and not db.list('tasks')
    assert http.post('/decision',headers=h,json=command).status_code==409 and state['consents']==1

def test_read_only_or_different_choice_never_presents(page):
    p,http,h,db,t,state,_=page
    assert http.get('/decision').status_code==403
    vals=http.get('/decision',headers=h).json()['choices']
    req=dict(digest=vals[0]['digest'],independent_review=True)
    assert http.post('/decision',headers=h,json=req).status_code==409
    assert http.post('/decision',headers={'X-Owner-View':p.window},json=req).status_code==403
    assert http.post('/decision',headers=h,json={**req,'actor':'not allowed'}).status_code==422
    assert not state['sends'] and not state['consents'] and not db.list('tasks')

def test_cancel_stays_cancelled_and_no_repeat(page):
    p,http,h,db,t,state,_=page
    state['failure']='cancel';v=http.get('/decision',headers=h).json()['choices'][0]
    req=dict(digest=v['digest'],independent_review=False)
    assert http.post('/decision',headers=h,json=req).status_code==200
    p.thread.join(10)
    assert http.get('/decision',headers=h).json()['stage']=='STOPPED_NO_REPLAY'
    assert http.post('/decision',headers=h,json=req).status_code==409
    assert state['consents']==1 and not state['retired'] and not state['sends']

def test_ordinary_workbench_reads_closed_source_no_attached_implementation_team(page,monkeypatch,tmp_path):
    """Unlike a desktop Store-only check, actually call the product's installed workbench HTTP project route."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from services.control_plane import owner_return,local_workbench
    from services.control_plane.main import create_app
    p,http,h,db,t,state,wins=page;c=p.offers[1]
    q=http.get('/decision',headers=h).json()['choices'][1]
    assert http.post('/decision',headers=h,json=dict(digest=q['digest'],independent_review=True)).status_code==200
    p.thread.join(12)
    assert len(wins)==1 and p.view_state['stage']=='CLOSED_PLANNING_ONLY'
    monkeypatch.setattr(hand,'os',SimpleNamespace(name='nt',getpid=__import__('os').getpid))
    monkeypatch.setattr(owner_return,'windows_interactive_file_owner',lambda *a,**kw:True)
    monkeypatch.setattr(hand,'_load',lambda ident:wins[0])
    monkeypatch.setattr(hand,'_own_process_slot',lambda path:nullcontext())
    dist=tmp_path/'minimal-test-page'
    (dist/'assets').mkdir(parents=True)
    (dist/'index.html').write_text('<!doctype html><head></head>',encoding='utf8')
    with hand.normal_writer(c.path,c.prior.pins.instance,c.build,c.project):
        app=create_app()
        local_workbench.install(app,dist,c.build,c.prior.pins.instance,native=None)
        with TestClient(app,base_url='http://127.0.0.1:17120') as desk:
            ready=desk.get('/api/v1/workbench/ready')
            assert ready.status_code==200 and ready.json()['instance']==c.prior.pins.instance
            result=desk.get('/api/v1/workbench/projects/'+c.project)
            assert result.status_code==200,result.text
            board=result.json()
            assert board['stage']=='AWAITING_APPROVAL' and board['native']['status']=='DISCONNECTED'
            assert not board['board']['orders'] and len(state['sends'])==6
