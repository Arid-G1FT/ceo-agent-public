"""A dedicated, ephemeral owner decision surface. No browser-provided project, seat, shell or billing values."""
import hmac
from copy import deepcopy
import json
from threading import Lock,Thread
from uuid import uuid4
from fastapi import FastAPI,Request
from fastapi.responses import HTMLResponse,JSONResponse
from pydantic import BaseModel,ConfigDict,StrictBool,Field
from . import dsh_cold_control as ctl,dsh_cold_accept as accept,dsh_cold_scope as safe
from .dsh_cold_intent import Intent

class Choice(BaseModel):
    model_config=ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    independent_review: StrictBool

def render(c):
    p=c.preview()
    return dict(digest=p['digest'],goal=p['goal'],scope=p['scope'],expires_at=p['expires_at'],
        project=p['project'],original_charge=p['original_cost'],route=p['native_roles'][0]['provider'],
        model=p['native_roles'][0]['model'],output_limits=[i['sdk_output_tokens'] for i in p['native_roles']],
        accepted_steps=[i['kind'] for i in p['accepted']],fixed_probes=p['fixed_probes'],
        new_readonly_proposal=1,extra_independent_review=p['extra_independent_review'],notice=p['notice'])

class Panel:
    """Only a verified local installation may initialize this with service-owned, genuinely unpaid private seats."""
    def __init__(self,short,with_review,consent_sha,port):
        safe.check(type(short) is Intent and not short.review and short.db is None and type(port) is int and
                   1024<=port<=65535 and len(consent_sha)==64 and all(c in "0123456789abcdef" for c in consent_sha),
                   "invalid trusted private owner surface")
        if with_review is not None:
            safe.check(type(with_review) is Intent and with_review.review and with_review.prior is short.prior and
                       with_review.bank is short.bank and (with_review.old,with_review.build,with_review.expiry)==
                       (short.old,short.build,short.expiry),"different optional review scope")
        self.offers=(short,with_review);self.consent=consent_sha;self.window=str(uuid4());self.lock=Lock()
        self.origin=f"http://127.0.0.1:{port}"
        self.view_state={"stage":"AWAITING_OWNER","project":short.project,"implementation_approved":False}
        self.thread=None;self.local_return=None
    def visible(self):
        with self.lock:
            result=deepcopy(self.view_state)
            if result['stage']=='AWAITING_OWNER':
                result['choices']=[render(i) for i in self.offers if i is not None]
        if self.local_return is not None and result['stage']=='CLOSED_PLANNING_ONLY':
            result['ordinary_return']=self.local_return.status(result)
        return result
    def destination(self):
        with self.lock:view=deepcopy(self.view_state)
        safe.check(self.local_return is not None,'no installed ordinary service')
        return self.local_return.destination(view)
    def _state(self,stage,**extra):
        with self.lock:self.view_state.update(stage=stage,**extra)
    def submit(self,choice):
        with self.lock:
            safe.check(self.view_state['stage']=='AWAITING_OWNER','already presented; no retry')
            c=self.offers[int(choice.independent_review)]
            safe.check(c is not None and c.preview()['digest']==choice.digest,'different or expired offer')
            self.view_state.update(stage='WAITING_FOR_NATIVE_OWNER',extra_independent_review=c.review,completed=0,
                                   selected=render(c),owner_received=False)
            self.thread=Thread(target=self._run,args=(c,),name='private-owner-cold-run',daemon=True)
            self.thread.start()
            return dict(self.view_state)
    def _run(self,c):
        step='NATIVE_CONFIRMATION_OR_RETIREMENT'
        try:
            ctl.approve(c,digest=c.digest,consent_sha=self.consent)
            self._state('PROBES',owner_received=True)
            for i in range(len(c.tickets)):
                step='PROBES' if i<4 else 'ORIGINAL_PROPOSAL' if i==4 else 'INDEPENDENT_REVIEW'
                self._state(step,completed=i)
                r=ctl.paid(c,i)
                if i==4:accept.record_proposal(c,r)
                if i==5:accept.record_review(c,r)
            step='NORMAL_HANDOFF'
            result=accept.handoff(c)
            self._state("CLOSED_PLANNING_ONLY",completed=len(c.tickets),result=result['stage'],old_charge='UNKNOWN',
                        signed_scope=c.digest,proposal_receipt=c.tickets[4],review_receipt=c.tickets[5] if c.review else None)
        except Exception:
            # Operator details/credentials, prompts and raw upstream content are never sent to the browser.
            self._state('STOPPED_NO_REPLAY',stopped_at=step)
        finally:
            # Release exclusive file ownership even on a genuine negative/late/unknown return.
            if c.db is not None:c.db.source.close()

def application(panel):
    safe.check(type(panel) is Panel,'trusted owner panel required')
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    from .dsh_cold_page import HTML
    @app.middleware('http')
    async def boundary(req,call_next):
        h=req.headers;local=panel.origin[7:]
        okay=(h.getlist('host')==[local] and not any(k in h for k in ('forwarded','x-forwarded-host','x-forwarded-for'))
              and (not h.getlist('origin') or h.getlist('origin')==[panel.origin])
              and (req.method=='GET' or h.getlist('origin')==[panel.origin]))
        if req.url.path.startswith('/decision'):
            values=h.getlist('x-owner-view')
            okay=okay and len(values)==1 and hmac.compare_digest(values[0],panel.window)
        if not okay:return JSONResponse({'detail':'只接受此本机工作台窗口。'},status_code=403)
        res=await call_next(req)
        res.headers.update({'Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
            'X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        return res
    @app.get('/')
    def page():return HTMLResponse(HTML)
    @app.get('/decision')
    def view():
        try:return panel.visible()
        except (safe.Ineligible,RuntimeError,ValueError):return JSONResponse({'detail':'原项目或有界报价不可用。'},409)
    @app.get('/decision/continue')
    def onward():
        try:return {'destination':panel.destination()}
        except (safe.Ineligible,RuntimeError,ValueError):return JSONResponse({'detail':'普通工作台尚未验证。'},409)
    @app.post('/decision')
    def decide(choice:Choice):
        try:return panel.submit(choice)
        except (safe.Ineligible,RuntimeError,ValueError):return JSONResponse({'detail':'此确认已耗用、已过期或源已变化。'},409)
    return app
