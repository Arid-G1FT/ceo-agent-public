"""A whole original SQLite project. Windows consent, exit observation, and provider are stand-ins."""
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
from dataclasses import replace
import sqlite3
import pytest
from packages.contracts.schemas import now
from services.control_plane import dsh_cold_control as ctrl,dsh_cold_scope as core,dsh_cold_intent as ci
from services.control_plane import dsh_native_team as sdk
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_cold_rebuilt_intent import offered
from tests.addendum.test_cold_history_rebuilt import held

@pytest.fixture
def controlled(offered,monkeypatch,tmp_path):
    db,t,p,b,opts,sent=offered
    state=dict(exited=False,consents=0,retired=0,sends=[],failure='',asked=[])
    p.proc=SimpleNamespace(exited=lambda:state['exited'])
    from scripts import local_kernel
    monkeypatch.setattr(local_kernel,'verify_release',lambda *a:True)
    monkeypatch.setattr(ctrl.native,'presenter',lambda i:nullcontext())
    monkeypatch.setattr(ctrl,'_backup_dir',lambda p:tmp_path)
    def consent(*a):
        state['consents']+=1;state['asked'].append(a)
        if state['failure']=='cancel': raise core.Ineligible("synthetic cancellation")
        if state['failure']=='race':db.insert('projects',dict(project_id=str(uuid4())))
    def retire(c,writer):
        ctrl._may_retire(c,writer)
        if state['failure']=='refuse':raise core.Ineligible('OS refused stop')
        state['exited']=True;state['retired']+=1
    monkeypatch.setattr(ctrl.windows_consent,'_confirm',consent);monkeypatch.setattr(ctrl,'_retire',retire)
    def send(sid,payload,*,sdk_output_tokens,before_send):
        before_send();state['sends'].append((sid,payload))
        if state['failure']=='unknown':raise TimeoutError('fixture interrupted')
        if state['failure']=='repeat':before_send()
        seat=b._seats[sid];mid=str(uuid4());seat._confirmed=True;seat._last_mid=mid;seat._last_turn=len(state['sends'])
        ans={'ready':True} if payload==sdk._bootstrap_packet() else (
          state['answer'](payload) if callable(state.get('answer')) else {'test_output':'for ledger only'})
        return sdk.DshReply(mid,ans,ImportedUsage(ref='dsh:'+mid,source_ref=f'dsh:{sid}:{mid}',status='OBSERVED',
                   input_tokens=10,output_tokens=5),native_usage_steps=((f"{sid}:{seat._last_turn}:1",10,5),))
    monkeypatch.setattr(b,'_send',send)
    c=ci.Intent(p,b,**opts)
    try:yield c,db,t,state,opts
    finally:
        if c.db is not None:c.db.source.close()

def approve(c):ctrl.approve(c,digest=c.digest,consent_sha='synthetic-no-Windows')
def test_same_source_actual_ledger_no_duplicate_or_implementation(controlled):
    c,old,t,f,o=controlled;approve(c);assert f['consents']==f['retired']==1 and not f['sends']
    for i in range(5):ctrl.paid(c,i)
    assert len(f['sends'])==5 and f['sends'][-1][1]==c.packet
    assert ctrl.row(c,4)['phase']=='OBSERVED' and ctrl.row(c,4)['billed_micros'] is None
    assert not c.db.list('tasks') and c.db.get('planning_cases',t.pid)['pending']==c.old
    for i in (4,5):
        with pytest.raises(core.Ineligible):ctrl.paid(c,i)
    assert len(f['sends'])==5
@pytest.mark.parametrize('fault',['cancel','race','refuse','unknown','repeat'])
def test_no_automatic_recovery_from_uncertainty(controlled,fault):
    c,old,t,f,_=controlled;f['failure']=fault
    if fault in ('cancel','race','refuse'):
        with pytest.raises(core.Ineligible):approve(c)
        assert not f['retired'] and not f['sends']
        with sqlite3.connect(old.path) as q:
            assert not q.execute("SELECT 1 FROM sqlite_schema WHERE name='ceo_verified_cold_epoch'").fetchone()
        old.event(t.pid,'NORMAL_LEGACY_WRITE',{},str(uuid4()))
        with pytest.raises(core.Ineligible):approve(c)
        assert f['consents']==1
    else:
        approve(c)
        with pytest.raises((core.Ineligible,TimeoutError)):ctrl.paid(c,0)
        assert ctrl.row(c,0)['phase']=='STARTED' and 'usage' not in ctrl.row(c,0)
        for i in (0,1):
            with pytest.raises(core.Ineligible):ctrl.paid(c,i)
        assert len(f['sends'])==1 and not c.db.list('tasks')
