"""Installer entry, deliberately not a shell command accepting identity/account/authorization from users or workorders."""
from .local_kernel import ROOT,verify_release
from services.control_plane import dsh_cold_panel as panel
from services.control_plane.dsh_cold_intent import Intent,OptionalReviewBudgetUnavailable
from services.control_plane import windows_consent
from services.control_plane.dsh_cold_scope import check
from contextlib import ExitStack
from threading import Thread
import time
import socket

def serve_verified(prior,bank,*,old_ticket,build,expires_at,consent_sha,show_url,offer_independent=True,normal_ports=None,baseline=None):
    """Bootstrap a local-only decision surface. Caller already owns unpaid native private seats and the incumbent observer."""
    import uvicorn
    from services.control_plane import local_workbench
    verify_release(ROOT,build);local_workbench.RUNNING_BUILD=build
    check(windows_consent.available(prior.pins.database,consent_sha),'pinned native owner confirmation unavailable')
    opts=dict(old_ticket=old_ticket,new_build=build,expires_at=expires_at)
    short=Intent(prior,bank,**opts)
    optional=None
    if offer_independent:
        try:optional=Intent(prior,bank,include_review=True,**opts)
        except OptionalReviewBudgetUnavailable:
            # Never treat expiry, changed physical file, or changed source/identities as optional.
            short.preview()
    with ExitStack() as stack:
        sock=stack.enter_context(socket.socket(socket.AF_INET,socket.SOCK_STREAM))
        sock.bind(('127.0.0.1',0));sock.listen(16)
        p=panel.Panel(short,optional,consent_sha,sock.getsockname()[1])
        app=panel.application(p);server=uvicorn.Server(uvicorn.Config(app,proxy_headers=False,access_log=False))
        if normal_ports is not None:
            from . import local_kernel
            from .local_cold_return import Return
            check(len(normal_ports)==2 and len(set(normal_ports))==2 and
                  all(type(v) is int and 1024<=v<=65535 for v in normal_ports),
                  "distinct preselected local ordinary ports required")
            # Reserve BOTH endpoints on this process before asking the owner or spending. No automatic fallback.
            listeners=local_kernel.bind_pair(stack,normal_ports)
            bridge=p.local_return=Return(short.project,prior.pins.instance,build,normal_ports,listeners)
            def await_handoff():
                try:
                    while not server.should_exit:
                        with p.lock:stage=p.view_state.get('stage');result=p.view_state.get('result')
                        if stage=='STOPPED_NO_REPLAY':return
                        if stage=='CLOSED_PLANNING_ONLY':
                            if result!='AWAITING_APPROVAL':return
                            p.thread.join()
                            if server.should_exit:return
                            local_kernel.serve_retained_implementation(prior.pins.database,prior.pins.instance,build,
                                short.project,normal_ports,bank=bank,consent_sha=consent_sha,baseline=baseline,local_return=bridge)
                            return
                        time.sleep(.1)
                except Exception:
                    # This owner window stays read-only. No fallback to another service and no rerun.
                    return
                finally:bridge.stop()
            th=Thread(target=await_handoff,name='ordinary-workbench-continuation',daemon=True);th.start()
            def finish():
                server.should_exit=True;bridge.stop();th.join()
            stack.callback(finish)
        show_url(p.origin+'/#'+p.window)
        server.run(sockets=[sock])
