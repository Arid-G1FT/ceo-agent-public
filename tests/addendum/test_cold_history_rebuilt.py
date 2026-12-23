"""Real current public Kernel and SQLite. Only the OS owner and DSH private turn transport are synthetic."""
from types import SimpleNamespace
from uuid import uuid4
from pathlib import Path
import pytest
from services.control_plane import dsh_native_team as sdk, native_bootstrap_meter as boot, native_direct_meter as fee
from services.control_plane import native_planning,workbench_external_funding as external,windows_consent,local_workbench
from services.control_plane.planning.contracts import ImportedUsage
from services.control_plane.owner_return import ExistingOwnerStore
from services.control_plane.dsh_cold_history import snapshot
from services.control_plane.dsh_cold_scope import Ineligible
from tests.addendum.test_dsh_cross_component import _setup

@pytest.fixture
def held(lab,monkeypatch,tmp_path):
    db,t,bank,sids,seats=_setup(lab,monkeypatch,tmp_path,"synthetic-cold-rebuild")
    sent=[]
    monkeypatch.setattr(windows_consent,"available",lambda *a:True)
    monkeypatch.setattr(windows_consent,"_confirm",lambda *a:None)
    def send(sid,pkt,*,sdk_output_tokens,before_send):
        before_send();sent.append((sid,pkt.get("kind","probe")))
        seat=seats[sids.index(sid)];mid=str(uuid4())
        if pkt==sdk._bootstrap_packet():ans={"ready":True}
        elif pkt["kind"]=="BASELINE":
            ans=dict(summary="Basic plan",mechanisms=["one method"],rationale="Based on the original sample",
                     evidence=["sample"],risks=["Check result independence"])
        elif pkt["kind"]=="TRIAGE":
            ans=dict(reason="SKIP",question="Is the evidence enough?",rationale="Independent scoped example",evidence=["sample"],invites=[])
        else:raise TimeoutError("fixture interrupted after booking")
        seat._confirmed=True;seat._last_mid=mid;seat._last_turn=len(sent)
        return sdk.DshReply(mid,ans,ImportedUsage(ref="dsh:"+mid,source_ref=f"dsh:{sid}:{mid}",status="OBSERVED",
            input_tokens=10,output_tokens=5),native_usage_steps=((f"{sid}:{len(sent)}:1",10,5),))
    monkeypatch.setattr(bank,"_send",send)
    show=t.view(db);t.act(db,SimpleNamespace(action="succeed",digest=show["digest"]),"synthetic")
    offer=external.view(db,t,db.get("planning_cases",t.pid))
    external.accept(db,t,digest=offer["digest"],choice_id=uuid4(),window=str(uuid4()),consent_sha="synthetic")
    for step in ("TRIAGE","PROPOSE"):
        native_planning.command(t,{"op":"next"});assert db.get("planning_cases",t.pid)["stage"]==step
    with pytest.raises(TimeoutError):native_planning.command(t,{"op":"next"})
    assert len(sent)==7
    yield db,t,bank,seats,db.get("planning_cases",t.pid)["pending"],sent

def test_checkpoint_only_no_authority(held):
    db,t,_,_,key,sent=held
    before=db.get("planning_cases",t.pid)
    a=snapshot(ExistingOwnerStore(Path(db.path)),t.pid,ticket=key)
    assert a["old_charge"]=="UNKNOWN" and not a["can_resume"] and not a["can_charge"]
    assert [x["kind"] for x in a["accepted"]]==["BASELINE","TRIAGE"]
    assert a["digest"]==snapshot(db,t.pid,ticket=key)["digest"] and db.get("planning_cases",t.pid)==before
    assert len(sent)==7 and not db.list("tasks")

@pytest.mark.parametrize("bad",["foreign_ticket","missing_owner_event","foreign_booking","altered_original"])
def test_source_change_is_not_permission(held,bad,monkeypatch):
    db,t,_,_,key,_=held
    if bad=="foreign_ticket":key=str(uuid4())
    elif bad=="missing_owner_event":
        g=db.get("settings",fee._OWNER+t.pid)
        with db.connect() as q:q.execute("DELETE FROM events WHERE project_id=? AND event_id=?",(t.pid,g["stamp"]))
    elif bad=="foreign_booking":db.update("settings",fee._row_id(t.pid,key),{"session":"bad"})
    else:
        rid=db.get("planning_cases",t.pid)["calls"][0]["ticket"]
        raw=db.get
        def corrupted_return(table,key):
            row=raw(table,key)
            return {**row,"stamp":"bad"} if (table,key)==("planning_records",rid) else row
        monkeypatch.setattr(db,"get",corrupted_return)
    from fastapi import HTTPException
    with pytest.raises((Ineligible,HTTPException)):snapshot(db,t.pid,ticket=key)
