"""Exercise new model evidence returning to the actual ordinary planning workload. All providers/OS mocked."""
import pytest
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4
from services.control_plane.store import Store
from services.control_plane import dsh_cold_accept as accept,dsh_cold_control as ctl,dsh_cold_intent as ci
from services.control_plane import dsh_cold_handoff as normal,dsh_cold_scope as core,native_direct_meter as fee
from services.control_plane.planning import delivery
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held,approve
from tests.addendum.test_native_renewal import plan

def harness(c,old,t,state,verdict):
    orig=old.get('planning_cases',t.pid)
    def answer(p):
        if p['kind']=='PROPOSE':
            out=plan([orig['spec']['lead'],*orig['spec']['executors']])
            out['evidence']=['sample']
            out['plan']['tasks'][1]['charter']['harness']='dsh'
            for n in out['plan']['nodes']:n['acceptance']=['inspect the scoped source']
            return out
        return {'review':dict(proposal=p['source']['proposal'],verdict=verdict,originals_verified=True,
            boundary_verified=True,budget_verified=True,evidence=['sample'],reason='Checked the task criterion against the source.'),
            'inspection':dict(task='w',criterion='inspect the scoped source',material='sample',
              assessment='The worker criterion requires observing the source, not a success string.')}
    state['answer']=answer

@pytest.mark.parametrize('six,verdict,result',[(False,'ACCEPT','REVIEW_PLAN'),(True,'ACCEPT','AWAITING_APPROVAL'),(True,'RETURN','PROPOSE')])
def test_bounded_receipts_handoff_without_implementation(controlled,monkeypatch,six,verdict,result):
    c0,old,t,state,opts=controlled
    c=ci.Intent(c0.prior,c0.bank,include_review=True,**opts) if six else c0
    published=[];monkeypatch.setattr(normal,'_publish',published.append)
    original=old.get('planning_cases',t.pid)
    debt=old.get('settings',fee._row_id(t.pid,c.old))
    harness(c,old,t,state,verdict)
    try:
        approve(c)
        for i in range(4):ctl.paid(c,i)
        actual=ctl.paid(c,4);assert accept.record_proposal(c,actual)==c.tickets[4]
        if six:
            review=ctl.paid(c,5);assert accept.record_review(c,review)==verdict
        else:
            with pytest.raises(core.Ineligible):ctl.paid(c,5)
        observed=c.db.get('planning_cases',t.pid)
        assert observed['calls'][:3]==original['calls'] and not observed['pending'] and not observed.get('approval')
        assert observed['stage']==result and not c.db.list('tasks') and not c.db.list('attempts')
        assert c.db.get('settings',fee._row_id(t.pid,c.old))==debt
        assert len(state['sends'])==5+int(six) and state['consents']==1
        assert delivery.checked(c.db,observed)['evidence']==['sample']
        assert accept.handoff(c)['stage']==result and len(published)==1
        assert old.get('planning_cases',t.pid)['version']==observed['version']
        # Only OS identity/protected local receipt are synthetic here; original source records,
        # earlier calls, SQLite fence and ordinary Store setup are the actual product components.
        from services.control_plane import owner_return
        monkeypatch.setattr(normal,'os',SimpleNamespace(name='nt',getpid=__import__('os').getpid))
        monkeypatch.setattr(owner_return,'windows_interactive_file_owner',lambda *a,**kw:True)
        monkeypatch.setattr(normal,'_load',lambda ident: published[0])
        monkeypatch.setattr(normal,'_own_process_slot',lambda path:nullcontext())
        for seq in range(2):
            with normal.normal_writer(c.path,c.prior.pins.instance,c.build,c.project):
                desktop=Store(c.path)
                desktop.event(c.project,'ALPHA_READBACK',{'run':seq},str(uuid4()))
                if verdict=='ACCEPT' and six:
                    assert delivery.reviewed(desktop,desktop.get('planning_cases',c.project))['evidence']==['sample']
                    from fastapi import HTTPException
                    with pytest.raises(HTTPException) as blocked:
                        delivery.approve(desktop,c.project,observed['decision'])
                    assert blocked.value.status_code==403
                assert not desktop.list('tasks') and desktop.get('settings',fee._row_id(t.pid,c.old))==debt
        with pytest.raises(Exception):old.event(t.pid,'LATE_ORDINARY_WRITE',{},'late')
    finally:
        if c.db is not None:c.db.source.close()
