"""Optional real Chromium on a local disposable source; no real owner dialog, desktop or model account."""
from contextlib import closing
import os,subprocess,socket,threading,time
import pytest,uvicorn
from services.control_plane import dsh_cold_panel as ui,dsh_cold_intent as ci,dsh_cold_handoff as hand
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held
from tests.addendum.test_cold_rebuilt_closure import harness

DRIVE="""
import os,sys
from playwright.sync_api import sync_playwright,expect
origin,fragment=sys.argv[1:]
with sync_playwright() as w:
    with w.chromium.launch(executable_path=os.environ.get('CEO_TEST_CHROME'),args=['--disable-gpu','--disable-background-networking'],headless=True) as browser:
        p=browser.new_page(viewport={'width':390,'height':844},reduced_motion='reduce')
        p.route('**/*',lambda r:r.continue_() if r.request.url.startswith(origin+'/') else r.abort())
        errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
        p.goto(origin+'/#'+fragment)
        p.locator('#go').wait_for();expect(p.locator('#go')).to_be_enabled(timeout=8000)
        assert not p.locator('#review').is_checked()
        assert '5 个逻辑' in p.locator('#meta').text_content()
        p.locator('#review').check();assert '6 个逻辑' in p.locator('#meta').text_content()
        assert all(p.locator(k).bounding_box()['x']+p.locator(k).bounding_box()['width']<=390 for k in ('article','#go','#meta','#reviewrow'))
        assert p.locator('#go').bounding_box()['height']>=44
        title=p.locator('#goal').inner_text(); meta=p.locator('#meta').inner_text()
        p.locator('#go').click()
        expect(p.locator('#status')).to_contain_text('AWAITING_APPROVAL',timeout=20000)
        p.reload()
        expect(p.locator('#status')).to_contain_text('AWAITING_APPROVAL',timeout=5000)
        assert p.locator('#go').is_disabled() and not errors
        assert p.locator('#goal').inner_text()==title and p.locator('#meta').inner_text()==meta
        expect(p.locator('#status')).to_contain_text('复核回执')
"""

def test_genuine_render_choose_optional_exact_grant(controlled,monkeypatch):
    runtime=os.environ.get('CEO_TEST_CHROMIUM_PYTHON')
    if not runtime:pytest.skip('explicit isolated Chromium runtime not provided')
    c,db,t,state,opts=controlled
    other=ci.Intent(c.prior,c.bank,include_review=True,**opts)
    harness(c,db,t,state,'ACCEPT')
    monkeypatch.setattr(hand,'_publish',lambda value:None)
    with closing(socket.socket()) as sock:
        sock.bind(('127.0.0.1',0));sock.listen(8)
        p=ui.Panel(c,other,'a'*64,sock.getsockname()[1])
        server=uvicorn.Server(uvicorn.Config(ui.application(p),proxy_headers=False,access_log=False,log_level='error'))
        bg=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True);bg.start()
        try:
            result=subprocess.run([runtime,'-c',DRIVE,p.origin,p.window],capture_output=True,text=True,timeout=35)
            assert result.returncode==0,result.stderr[-1500:]
            assert state['consents']==1 and len(state['sends'])==6 and not db.list('tasks')
        finally:server.should_exit=True;bg.join(6)
