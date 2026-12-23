"""Restart at genuine logical boundaries. Windows/DPAPI/DSH simulated; the database transactions are original."""
from contextlib import nullcontext
from types import SimpleNamespace
import sqlite3
import pytest
from services.control_plane import dsh_cold_status as status,dsh_cold_accept as accept,dsh_cold_control as ctrl
from services.control_plane import dsh_cold_handoff as hand, dsh_cold_scope as safe
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held,approve
from tests.addendum.test_cold_rebuilt_closure import harness

def digest(db):
    with sqlite3.connect(db.path) as q:
        return q.execute("SELECT count(*) FROM events").fetchone()[0],q.execute("SELECT count(*) FROM settings").fetchone()[0]

@pytest.mark.parametrize('stage',['not_started','before_dispatch','incomplete','accepted','publish_error'])
def test_read_only_restart_and_exact_terminal_commit(controlled,monkeypatch,stage):
    c,old,t,state,_=controlled;stored=[]
    if stage in ('accepted','publish_error'):harness(c,old,t,state,'ACCEPT')
    if stage!='not_started':approve(c)
    if stage in ('accepted','publish_error'):
        for i in range(4):ctrl.paid(c,i)
        reply=ctrl.paid(c,4)
        if stage=='accepted':
            monkeypatch.setattr(hand,'_publish',stored.append)
            accept.record_proposal(c,reply)
            assert len(stored)==1
        else:
            def partial(v):
                stored.append(v);raise OSError('fixture storage unavailable')
            monkeypatch.setattr(hand,'_publish',partial)
            with pytest.raises(OSError):accept.record_proposal(c,reply)
    if stage=='incomplete':
        state['failure']='unknown'
        with pytest.raises(TimeoutError):ctrl.paid(c,0)
    if c.db is not None:c.db.source.close() # standard kernel process loses all volatile authorities
    before=digest(old)
    first=status.inspect(c.path,c.project);again=status.inspect(c.path,c.project)
    assert first==again and digest(old)==before and not first['may_charge'] and not first['may_dispatch']
    if stage=='not_started':
        assert first['stage']=='NO_COMMITTED_RECOVERY';return
    assert first['original_charge']=='UNKNOWN' and not old.list('tasks')
    if stage=='before_dispatch':assert first['logical_steps']==['NOT_BOOKED']*5
    if stage=='incomplete':
        assert first['stage']=='WAIT_OR_HOLD_UNRESOLVED_NO_RETRY' and first['logical_steps']==['STARTED']+['NOT_BOOKED']*4
    if stage in ('accepted','publish_error'):
        from services.control_plane import owner_return
        monkeypatch.setattr(hand,'os',SimpleNamespace(name='nt',getpid=__import__('os').getpid))
        monkeypatch.setattr(owner_return,'windows_interactive_file_owner',lambda *a,**kw:True)
        monkeypatch.setattr(hand,'_load',lambda ident:stored[0])
        monkeypatch.setattr(hand,'_own_process_slot',lambda path:nullcontext())
        if stage=='accepted':
            assert first['stage']=='NORMAL_REOPEN_REQUIRES_PROTECTED_RECEIPT'
            with hand.normal_writer(c.path,c.prior.pins.instance,c.build,c.project):
                from services.control_plane.store import Store
                assert Store(c.path).get('planning_cases',c.project)['stage']=='REVIEW_PLAN'
        else:
            assert first['stage']=='PRIVATE_LIVENESS_NOT_PROVEN_NO_AUTOMATIC_RESTART'
            with pytest.raises(safe.Ineligible):
                with hand.normal_writer(c.path,c.prior.pins.instance,c.build,c.project):pass
    assert not first['may_replay']

def test_verified_cost_is_retained_when_seat_declines(controlled,monkeypatch):
    from dataclasses import replace
    c,old,t,state,_=controlled;approve(c)
    sent=c.bank._send
    def decline(*a,**kw):
        r=sent(*a,**kw)
        return replace(r,answer={'ready':False})
    monkeypatch.setattr(c.bank,'_send',decline)
    with pytest.raises(safe.Ineligible,match="usage recorded"):ctrl.paid(c,0)
    r=ctrl.row(c,0)
    assert r['phase']=='OBSERVED_REJECTED' and r['step_counts']==[[10,5]]
    assert r['usage']['input_tokens']==10 and r['usage']['output_tokens']==5
    assert r['billed_micros'] is None and r['external_cost']=='PENDING'
    for index in [0,1]:
        with pytest.raises(safe.Ineligible):ctrl.paid(c,index)
    c.db.source.close()
    assert len(state['sends'])==1 and not old.list('tasks')
    assert status.inspect(c.path,c.project)['stage']=='PAID_OBSERVED_REJECTED_NO_RETRY'

def test_timely_paid_observed_after_expiry_not_new_authority(controlled,monkeypatch):
    from datetime import timedelta
    c,old,t,state,_=controlled;approve(c)
    sent=c.bank._send
    def delayed(*args,**kwargs):
        reply=sent(*args,**kwargs)
        monkeypatch.setattr(ctrl,'now',lambda:c.expiry+timedelta(seconds=1))
        return reply
    monkeypatch.setattr(c.bank,'_send',delayed)
    with pytest.raises(safe.Ineligible,match='usage recorded'):ctrl.paid(c,0)
    r=ctrl.row(c,0)
    assert c.bank.probe_verified(c.ids[0],r['mid']) and r['phase']=='OBSERVED_AFTER_EXPIRY'
    assert r['step_counts']==[[10,5]] and r['billed_micros'] is None
    for i in (0,1):
        with pytest.raises(safe.Ineligible):ctrl.paid(c,i)
    assert len(state['sends'])==1
    c.db.source.close()
    assert status.inspect(c.path,c.project)['stage']=='PAID_OBSERVED_AFTER_EXPIRY_NO_RETRY'
