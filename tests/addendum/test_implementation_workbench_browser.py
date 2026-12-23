"""Desktop local HTTP service + actual React browser; Windows owner, DSH SDK and funding provider are simulated."""
import os
from contextlib import ExitStack
from pathlib import Path
from socket import socket
from threading import Thread
import subprocess
import pytest
import uvicorn
from scripts import local_kernel
from services.control_plane import native_implementation_generation as gen,workbench_owner
from tests.addendum.test_native_implementation_generation import recovered,controlled,offered,held

BROWSER=r"""
from playwright.sync_api import sync_playwright,expect
import os,sys,time,urllib.request
url,pid=sys.argv[1:]; end=time.monotonic()+12
while True:
    try: urllib.request.urlopen(url+'/api/v1/workbench/ready',timeout=1).close();break
    except OSError:
        if time.monotonic()>end:raise
        time.sleep(.15)
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=os.environ['CEO_TEST_CHROME'],args=['--no-sandbox'])
    p=browser.new_page(viewport={'width':390,'height':844},reduced_motion='reduce')
    p.goto(url+'/decisions?project='+pid,wait_until='domcontentloaded')
    expect(p.get_by_role('region',name='本轮实施经费')).to_contain_text('外部账单',timeout=20000)
    confirm=p.get_by_role('button',name='确认实施范围并派单')
    expect(confirm).to_be_enabled()
    confirm.click()
    view=p.get_by_role('region',name='实施调用记录')
    expect(view).to_contain_text('自动推进已停止',timeout=20000)
    expect(view).to_contain_text('旧规划仍有 1 笔用量未知，本轮另有 1 笔已发未结')
    p.reload(wait_until='domcontentloaded')
    expect(view).to_contain_text('实际外部账单待核',timeout=15000)
    expect(confirm).to_have_count(0)
    browser.close()
"""

def test_actual_ordinary_mobile_display_and_automatic_unknown_stop(recovered,monkeypatch):
    runtime=os.environ.get('CEO_TEST_CHROMIUM_PYTHON');dist=os.environ.get('CEO_TEST_VERIFIED_WEB_DIST')
    if not (runtime and dist):pytest.skip('explicit Chromium and compiled matching ordinary frontend required')
    c,db,fx,ref,old=recovered
    t=gen.candidate(db,bank=c.bank,pid=c.project,instance=c.prior.pins.instance,build=c.build)
    grants=[];monkeypatch.setattr(workbench_owner,'verify_owner',lambda d,show,cmd,sha:grants.append(show['digest']))
    fx['failure']='unknown';monkeypatch.setattr(c.bank,'close',lambda:None)
    hosts=[];run=uvicorn.Server.run
    def server_run(server,*a,**kw):
        hosts.append(server);return run(server,*a,**kw)
    monkeypatch.setattr(uvicorn.Server,'run',server_run)
    failures=[]
    with ExitStack() as st:
        socks=[st.enter_context(socket()) for _ in range(2)]
        for sock in socks:sock.bind(('127.0.0.1',0))
        ports=tuple(s.getsockname()[1] for s in socks)
        monkeypatch.setattr(local_kernel,'bind_pair',lambda stack,pp:socks if pp==ports else ())
        def serve():
            try:local_kernel._serve_validated(c.path,Path(dist),c.build,t.instance,c.project,ports,
                       '1'*64,None,None,None,None,retained=t)
            except BaseException as e:failures.append(type(e).__name__)
        th=Thread(target=serve,daemon=True);th.start()
        try:
            result=subprocess.run([runtime,'-c',BROWSER,'http://127.0.0.1:'+str(ports[0]),c.project],
                                 capture_output=True,text=True,timeout=60)
            assert result.returncode==0,result.stderr[-3500:]
        finally:
            for server in hosts:server.should_exit=True
            th.join(8)
            if th.is_alive():
                for server in hosts:server.force_exit=True
                th.join(4)
    assert len(grants)==1 and len(fx['sends'])==7 and not failures and not db.list('attempts')
    assert len(db.list('tasks','project_id',c.project))==2 and db.get('settings',ref['held'])['phase']=='STARTED'
