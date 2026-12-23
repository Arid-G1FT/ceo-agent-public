from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4
from pathlib import Path
from types import MappingProxyType
import pytest
from packages.contracts.schemas import now
from services.control_plane import dsh_cold_desktop as desk,dsh_cold_intent as ci,local_workbench,dsh_native_team as sdk
from services.control_plane.dsh_cold_scope import Ineligible
from tests.addendum.test_cold_history_rebuilt import held

@pytest.fixture
def offered(held,monkeypatch,tmp_path):
    db,t,old,seats,key,sent=held
    prior=desk.Desktop.__new__(desk.Desktop)
    prior.pins=SimpleNamespace(project=t.pid,instance=t.instance,build=t.build,database=Path(db.path))
    prior.attestation='a'*64;prior.observe=lambda:prior.attestation
    fresh=[]
    for i,s in enumerate(seats):
        sid=str(uuid4());pipe=SimpleNamespace(live=lambda:True,session_id=sid,_proc=SimpleNamespace(pid=7000+i))
        f=sdk.ClosedDshSeat(pipe,provider='openai-direct',model=s._model,effort='max',server_version="fixture")
        f.private_paths=[tmp_path/f"fresh-{i}-{j}" for j in range(3)];f.install_pins=(*s.install_pins[:2],f'{20+i:064x}')
        f.sdk_output_tokens=512;f.startup_receipt=f'{80+i:064x}';fresh.append(f)
    bank=sdk.DshProjectClient(t.pid,fresh,SimpleNamespace(is_running=lambda:True));build='b'*40
    monkeypatch.setattr(local_workbench,"RUNNING_BUILD",build)
    return db,t,prior,bank,dict(old_ticket=key,new_build=build,expires_at=now()+timedelta(hours=1)),sent

def test_optional_decision_is_a_different_scope_and_neither_spends(offered):
    db,t,p,b,opts,sent=offered
    small=ci.Intent(p,b,**opts);wide=ci.Intent(p,b,include_review=True,**opts)
    a=small.preview();w=wide.preview()
    assert a['fixed_probes']==4 and a['extra_independent_review']==0 and len(a['new_tickets'])==5
    assert w['extra_independent_review']==1 and len(w['new_tickets'])==6 and w['digest']!=a['digest']
    assert w['native_roles'][0]['actor']!=w['native_roles'][3]['actor'] and not w['permits_implementation']
    w['native_roles'][0]['actor']='ignored';assert w!=wide.preview() and len(sent)==7
    assert db.get('planning_cases',t.pid)['pending']==opts['old_ticket'] and not db.list('tasks')

@pytest.mark.parametrize("bad",["changed_instance","wrong_route","dead_seat","overlap","old_proposal","expiry"])
def test_no_grant_on_ineligible_new_source(offered,bad):
    db,t,p,b,opts,sent=offered
    a=ci.Intent(p,b,**opts);s=list(b._seats.values())
    if bad=="changed_instance":p.pins.instance=str(uuid4())
    elif bad=="wrong_route":s[0]._provider='foreign'
    elif bad=="dead_seat":s[1]._pipe.live=lambda:False
    elif bad=="overlap":s[1].private_paths[0]=s[0].private_paths[0]/"nested"
    elif bad=="old_proposal":db.update('planning_cases',t.pid,{'pending':str(uuid4())})
    else:a.expiry=now()-timedelta(seconds=1)
    from fastapi import HTTPException
    with pytest.raises((Ineligible,HTTPException)):a.preview()
    assert len(sent)==7 and not b._probe_started and not db.list('tasks')
