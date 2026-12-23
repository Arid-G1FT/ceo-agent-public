"""Source tests for the actual sole-entry journey. Real sockets/SQLite/Chromium; simulated OS, release & model."""
from contextlib import closing, nullcontext
import os
from pathlib import Path
from socket import socket
from threading import Thread
import subprocess,time
from types import SimpleNamespace
from uuid import uuid4
import pytest,uvicorn
from scripts import local_cold_workbench as entry,local_kernel
from services.control_plane import dsh_cold_handoff as hand,owner_return,workbench_owner,dsh_native_team as sdk
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_cold_rebuilt_closure import harness
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held
from tests.addendum.test_native_execution import submit


def test_occupied_normal_endpoint_fails_before_presenting_or_spending(controlled,monkeypatch):
    c,_,_,state,_=controlled
    monkeypatch.setattr(entry,'verify_release',lambda *a:True)
    monkeypatch.setattr(entry.windows_consent,'available',lambda *a:True)
    with closing(socket()) as used,closing(socket()) as free:
        used.bind(('127.0.0.1',0));free.bind(('127.0.0.1',0))
        ports=free.getsockname()[1],used.getsockname()[1];free.close()
        with pytest.raises(OSError):
            entry.serve_verified(c.prior,c.bank,old_ticket=c.old,build=c.build,expires_at=c.expiry,consent_sha='a'*64,
                show_url=lambda _:pytest.fail('must not present'),normal_ports=ports)
        with closing(socket()) as released:released.bind(('127.0.0.1',ports[0]))
    assert not state['sends'] and not state['consents'] and not state['retired']


BROWSER=r"""
from playwright.sync_api import sync_playwright,expect
from urllib.parse import urlsplit
from urllib.request import urlopen
import sys,time,os
cold,project,case=sys.argv[1:]
for _ in range(200):
    try:urlopen(cold.split('/#')[0],timeout=.3).close();break
    except OSError:time.sleep(.05)
with sync_playwright() as pw:
    b=pw.chromium.launch(executable_path=os.environ['CEO_TEST_CHROME'],args=['--no-sandbox'])
    ctx=b.new_context(viewport={'width':390,'height':844},reduced_motion='reduce')
    ctx.route('**/*',lambda r:r.continue_() if urlsplit(r.request.url).hostname=='127.0.0.1' else r.abort())
    p=ctx.new_page();p.goto(cold,wait_until='domcontentloaded')
    expect(p.get_by_role('button',name='在 Windows Hello 核对这项授权')).to_be_enabled()
    def cont():return p.evaluate("async()=> (await fetch('/decision/continue',{headers:{'X-Owner-View':sessionStorage.getItem('ceo-cold-view')}})).status")
    assert cont()==409
    if case!='narrow':p.locator('#review').check()
    p.locator('#go').click()
    next_=p.get_by_role('link',name='进入原项目工作台')
    if case in ('cancel','narrow','unavailable'):
        if case=='cancel':expect(p.locator('#status')).to_contain_text('已停止',timeout=12000)
        elif case=='narrow':expect(p.locator('#status')).to_contain_text('REVIEW_PLAN',timeout=12000)
        else:expect(p.locator('#handoff')).to_contain_text('未通过核对',timeout=12000)
        expect(next_).to_have_count(0);p.reload(wait_until='domcontentloaded')
        expect(p.locator('#go')).to_be_disabled();assert cont()==409
    else:
        expect(next_).to_be_visible(timeout=18000)
        p.reload(wait_until='domcontentloaded');expect(next_).to_be_visible(timeout=18000)
        expect(p.locator('#go')).to_be_disabled();next_.click()
        expect(p.get_by_role('region',name='本轮实施经费')).to_contain_text('独审通过，尚未批准实施',timeout=18000)
        assert len(ctx.pages)==1 and urlsplit(p.url).path=='/decisions' and urlsplit(p.url).query=='project='+project
        assert urlsplit(p.url).port!=urlsplit(cold).port and not urlsplit(p.url).fragment
        assert p.evaluate('document.referrer')==''
        p.get_by_role('button',name='确认实施范围并派单').click()
        view=p.get_by_role('region',name='实施调用记录')
        expect(view).to_contain_text('已核回执 7 次',timeout=25000)
        p.reload(wait_until='domcontentloaded');expect(view).to_contain_text('供应商 token 小计 119',timeout=16000)
        expect(p.get_by_role('button',name='确认实施范围并派单')).to_have_count(0)
    b.close()
"""


@pytest.mark.parametrize('case',['accept','narrow','cancel','unavailable'])
def test_real_browser_from_only_original_url(controlled,monkeypatch,case):
    runtime=os.environ.get('CEO_TEST_CHROMIUM_PYTHON'); dist=os.environ.get('CEO_TEST_VERIFIED_WEB_DIST')
    if not (runtime and dist):pytest.skip('explicit matching compiled fixture and Chromium required')
    c,db,old,state,_=controlled;harness(c,db,old,state,'ACCEPT')
    if case=='cancel':state['failure']='cancel'
    plan=state['answer']
    def answer(packet):
        out=plan(packet)
        if packet['kind']=='PROPOSE':next(n for n in out['plan']['nodes'] if n['key']=='w')['budget']['requests']=3
        return out
    state['answer']=answer
    receipt=[];executions=[];signed=[];hosts=[];urls=[];errors=[]
    monkeypatch.setattr(entry,'verify_release',lambda *a:Path(dist));monkeypatch.setattr(local_kernel,'verify_release',lambda *a:Path(dist))
    monkeypatch.setattr(hand,'_publish',receipt.append);monkeypatch.setattr(hand,'_load',lambda ident:receipt[0])
    monkeypatch.setattr(hand,'_own_process_slot',lambda path:nullcontext());monkeypatch.setattr(hand,'os',SimpleNamespace(name='nt',getpid=os.getpid))
    monkeypatch.setattr(owner_return,'windows_interactive_file_owner',lambda *a,**kw:True)
    monkeypatch.setattr(entry.windows_consent,'available',lambda *a:True);monkeypatch.setattr(c.bank,'close',lambda:None)
    if case=='unavailable':monkeypatch.setattr(local_kernel,'_identity',lambda *a:(_ for _ in ()).throw(RuntimeError('fixture wrong build')))
    orig=c.bank._send;seats=list(c.bank._seats)
    answers=[(1,{'action':'claim','start':True}),(1,submit('plan')),(3,{'action':'review','conclusion':'PASSED','reason':'read original plan'}),
      (2,{'action':'claim','start':True}),(2,{'action':'files','write':[{'path':'site/index.html','content':'fixture'}]}),
      (2,submit('site')),(3,{'action':'review','conclusion':'PASSED','reason':'verified with original artifact'})]
    def approval(d,shown,cmd,sha):
        # Rendering + navigation alone must never dispatch a workorder or spend extra.
        assert state['consents']==1 and len(state['sends'])==6 and not executions and not d.list('tasks')
        assert shown['funding']['purpose']=='EXECUTION_ONLY'
        signed.append(shown['digest'])
    monkeypatch.setattr(workbench_owner,'verify_owner',approval)
    def send(sid,pkt,*,sdk_output_tokens,before_send):
        if not signed:return orig(sid,pkt,sdk_output_tokens=sdk_output_tokens,before_send=before_send)
        before_send();ix=len(executions);role,out=answers[ix];assert seats.index(sid)==role
        mid=str(uuid4());before_send.on_prompt_ack(sid,mid);seat=c.bank._seats[sid];seat._last_mid=mid;seat._last_turn=10+ix
        step=f'{sid}:{10+ix}:1';executions.append(mid)
        return sdk.DshReply(mid,out,ImportedUsage(ref='dsh:'+mid,source_ref=f'dsh:{sid}:{mid}',status='OBSERVED',
            input_tokens=3,output_tokens=4),native_usage_steps=((step,3,4),),reported_token_steps=((step,3,4,17,6,4),))
    monkeypatch.setattr(c.bank,'_send',send)
    run=uvicorn.Server.run
    def serve(server,*a,**kw):hosts.append(server);return run(server,*a,**kw)
    monkeypatch.setattr(uvicorn.Server,'run',serve)
    with closing(socket()) as a,closing(socket()) as b:
        for s in (a,b):s.bind(('127.0.0.1',0))
        ports=a.getsockname()[1],b.getsockname()[1]
    def start():
        try:entry.serve_verified(c.prior,c.bank,old_ticket=c.old,build=c.build,expires_at=c.expiry,consent_sha='a'*64,show_url=urls.append,normal_ports=ports)
        except BaseException as e:errors.append(type(e).__name__)
    th=Thread(target=start,daemon=True);th.start()
    try:
        for _ in range(70):
            if urls:break
            time.sleep(.1)
        assert len(urls)==1 and not state['sends'] and not state['consents']
        r=subprocess.run([runtime,'-c',BROWSER,urls[0],c.project,case],capture_output=True,text=True,timeout=70)
        assert r.returncode==0,r.stderr[-3500:]
    finally:
        for server in hosts:server.should_exit=True
        th.join(8)
    assert not errors and not th.is_alive() and len(urls)==state['consents']==1
    assert len(signed)==int(case=='accept') and len(executions)==(7 if case=='accept' else 0)
    assert len(db.list('attempts'))==len(db.list('reviews'))==(2 if case=='accept' else 0)
    assert len(state['sends'])=={'accept':6,'unavailable':6,'narrow':5,'cancel':0}[case]
    if case=='accept':assert db.get('projects',c.project)['status']=='COMPLETED'

@pytest.mark.parametrize('changed', ['project','instance','build','epoch','plan_id','review_id','purpose','cancelled','foreign_pair','gone'])
def test_unverified_source_never_offers_navigation(monkeypatch,changed):
    """In-memory response variations only. No authority can originate at these readback endpoints."""
    from contextlib import ExitStack
    from scripts.local_cold_return import Return
    from services.control_plane.dsh_cold_scope import Ineligible
    from services.control_plane.host_common import fingerprint
    project,instance,plan,review=(str(uuid4()) for _ in range(4));build='a'*40;epoch='b'*64
    v=dict(stage='CLOSED_PLANNING_ONLY',result='AWAITING_APPROVAL',proposal_receipt=plan,review_receipt=review,signed_scope=epoch)
    source=dict(project_id=project,instance=instance,build=build,epoch=epoch,plan_id=plan,review_id=review)
    purpose='EXECUTION_ONLY';second_ok=True
    with ExitStack() as st:
        socks=[st.enter_context(socket()) for _ in range(2)]
        for s in socks:s.bind(('127.0.0.1',0))
        ports=tuple(s.getsockname()[1] for s in socks)
        r=Return(project,instance,build,ports,socks)
        server=SimpleNamespace(started=True,should_exit=False)
        def readport(port):
            def read(path,mime=None):
                if path=='/api/v1/workbench/ready':
                    return {'service':'ceo-agent-kernel','instance':instance,'build':build if second_ok or port==ports[0] else 'c'*40}
                if path=='/decisions':return f'<meta name="kernel-release" content="{build}/{instance}">'
                assert port==ports[0] and path=='/api/v1/workbench/projects/'+project
                offer=dict(source=source,funding=dict(purpose=purpose),blocked=[])
                return dict(project_id=project,stage='AWAITING_APPROVAL',revoked=False,owner_available=True,
                            native={'status':'CONNECTED'},approval={**offer,'digest':fingerprint(offer)})
            return read
        monkeypatch.setattr(local_kernel,'_reader',readport)
        with r.live(server,socks):
            assert r.destination(v)==f'http://127.0.0.1:{ports[0]}/decisions?project={project}'
            if changed=='purpose':purpose='PLANNING_ONLY'
            elif changed=='cancelled':v['stage']='STOPPED_NO_REPLAY'
            elif changed=='gone':server.should_exit=True
            elif changed=='foreign_pair':second_ok=False
            else:source['project_id' if changed=='project' else changed]='changed'
            with pytest.raises(Ineligible):r.destination(v)
        assert r.status(v)!='READY'
