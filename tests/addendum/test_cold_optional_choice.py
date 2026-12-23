from copy import deepcopy
import pytest
from fastapi.testclient import TestClient
from services.control_plane import dsh_cold_intent as ci,dsh_cold_scope as safe,dsh_native_team as sdk
from tests.addendum.test_cold_rebuilt_control import controlled,offered,held
from scripts import local_cold_workbench as entry

@pytest.fixture(autouse=True)
def four_original_business_requests(monkeypatch):
    monkeypatch.setattr(entry,'verify_release',lambda *a:True)  # synthetic release identity; actual release checked separately
    actual=sdk.bind_unenrolled
    def register(*a,**kw):
        kw['brief_template']=deepcopy(kw['brief_template'])
        kw['brief_template']['budget']['requests']=4
        return actual(*a,**kw)
    monkeypatch.setattr(sdk,'bind_unenrolled',register)

def test_one_remaining_offer_exposes_real_narrow_choice(controlled,monkeypatch):
    import uvicorn
    c,db,t,state,opts=controlled
    seen=[]
    def take(server,*,sockets):
        origin=seen[0].split('/#')[0];key=seen[0].split('/#')[1]
        with TestClient(server.config.app,base_url=origin) as client:
            vals=client.get('/decision',headers={'X-Owner-View':key}).json()['choices']
            assert len(vals)==1 and vals[0]['project']==c.project and vals[0]['extra_independent_review']==0
            assert client.post('/decision',headers={'Origin':origin,'X-Owner-View':key},json={'digest':vals[0]['digest'],'independent_review':True}).status_code==409
    monkeypatch.setattr(uvicorn.Server,'run',take)
    entry.serve_verified(c.prior,c.bank,old_ticket=c.old,build=c.build,expires_at=c.expiry,consent_sha='a'*64,show_url=seen.append)
    assert len(seen)==1 and not state['sends'] and not state['consents']

def test_non_budget_failure_not_converted_to_narrow_approval(controlled,monkeypatch):
    c,db,t,state,opts=controlled;seen=[]
    old=entry.Intent
    def changed(*args,**kw):
        if kw.get('include_review'):raise safe.Ineligible('fixture actual source changed')
        return old(*args,**kw)
    monkeypatch.setattr(entry,'Intent',changed)
    with pytest.raises(safe.Ineligible,match='source changed'):
        entry.serve_verified(c.prior,c.bank,old_ticket=c.old,build=c.build,expires_at=c.expiry,consent_sha='a'*64,show_url=seen.append)
    assert not seen and not state['sends'] and not state['consents']
