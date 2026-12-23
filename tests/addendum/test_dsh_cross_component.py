"""Integrated contract test; ONLY the OS, model output and owner interaction are synthetic."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from packages.contracts.schemas import now
from services.control_plane import local_workbench, native_bootstrap_meter, native_direct_meter
from services.control_plane import dsh_native_team as sdk
from services.control_plane.planning import engineering
from services.control_plane.planning.contracts import ImportedUsage


def _setup(lab,monkeypatch,tmp_path,key):
    db=lab.db
    monkeypatch.setenv("CEO_AGENT_PLANNING","1")
    monkeypatch.setattr(local_workbench,"RUNNING_BUILD","a"*40)
    reg=engineering.register(db,key=key,goal="Check initial project consent and native role chain")
    pid=reg["project_id"]
    engineering.revise(db,pid,reg["version"],"Evaluate one isolated fixture document. No publication.")
    instance=local_workbench.identify(db)
    roles=["lead","manager","worker","reviewer"]
    rows=[]
    for i in range(4):
        sid=str(uuid4()); pipe=SimpleNamespace(live=lambda:True,session_id=sid,_proc=SimpleNamespace(pid=5000+i))
        seat=sdk.ClosedDshSeat(pipe,provider="openai-direct",model="gpt-6.2-astra",effort="max",server_version="fixture")
        seat.private_paths=[tmp_path/f"{i}-{j}" for j in range(3)]
        seat.install_pins=("1"*64,"2"*64,str(3+i)*64)
        seat.sdk_output_tokens=512
        seat.startup_receipt=str(i+5)*64
        rows.append(seat)
    bank=sdk.DshProjectClient(pid,rows,SimpleNamespace(is_running=lambda:True))
    ids=[s.session_id for s in rows]
    brief=dict(mode="OFFLINE",lead="1"*64,reviewer="2"*64,executors=["3"*64,"4"*64],
       materials=[dict(id="sample",version="1",summary="Synthetic fixture only")],
       quality="Independent output evidence",execution_tools=["text","files"],
       execution_budget=dict(requests=10,tokens=8000),budget=dict(requests=20,tokens=20000,cash_micros=0,max_call_tokens=500),
       expires_at=(now()+timedelta(hours=4)).isoformat(),search_until=(now()+timedelta(hours=2)).isoformat(),
       target=1,max_paths=1,duplicate_limit=1,roundtable=False)
    team=sdk.bind_unenrolled(db,pid=pid,build=local_workbench.RUNNING_BUILD,instance=instance,bank=bank,
          ordered_sessions=ids,role_by_seat=dict(zip(ids,roles)),brief_template=brief)
    return db,team,bank,ids,rows


def test_new_registration_without_premature_authority_then_single_enrollment(lab,monkeypatch,tmp_path):
    db,team,bank,ids,rows=_setup(lab,monkeypatch,tmp_path,"synthetic-opening")
    pid=team.pid
    calls=[]; confirmed=[]
    monkeypatch.setattr(native_bootstrap_meter.windows_consent,"_confirm",lambda *args:confirmed.append("SYNTHETIC"))
    def fixture_send(sid,packet,*,sdk_output_tokens,before_send):
        assert packet==sdk._bootstrap_packet() and sdk_output_tokens==512 and confirmed==["SYNTHETIC"]
        before_send(); calls.append(sid); mid=str(uuid4())
        seat=rows[ids.index(sid)]; seat._confirmed=True; seat._last_mid=mid; seat._last_turn=1
        return sdk.DshReply(mid,{"ready":True},ImportedUsage(ref="dsh:"+mid,source_ref=f"dsh:{sid}:{mid}",status="OBSERVED",
                            input_tokens=10,output_tokens=5),native_usage_steps=((f"{sid}:1:1",10,5),))
    monkeypatch.setattr(bank,"_send",fixture_send)
    view=team.view(db)
    assert view["bootstrap_status"]=="NO_GRANT" and not calls and not confirmed and not bank.actors
    assert not db.list("tasks","project_id",pid) and not db.list("host_capabilities")
    receipt=team.act(db,SimpleNamespace(action="succeed",digest=view["digest"]),"synthetic-only")
    assert receipt["kind"]=="INITIAL" and list(bank.actors)==ids and calls==ids and len(confirmed)==1
    state=db.get("planning_cases",pid)
    assert state["authorization"] and state["engineering"]["initial_roster"]["digest"]==receipt["digest"]
    assert not state["engineering"].get("succession") and not db.list("tasks","project_id",pid)
    assert native_bootstrap_meter.bootstrap_state(db,team)["status"]=="CONSUMED"
    # The paid probe approval was not a blanket allowance for subsequent operational work.
    assert not db.list("settings","setting_id",native_direct_meter._OWNER+pid)

    # Exercise the actual same workbench route used by the desktop page after INITIAL.
    # Only underlying DSH/OS and owner proof are test doubles, never production evidence.
    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app
    from services.control_plane import windows_consent
    monkeypatch.setattr(windows_consent,"available",lambda *args:True)
    dist=tmp_path/"console"; (dist/"assets").mkdir(parents=True)
    (dist/"index.html").write_text("<head></head>")
    app=create_app(); local_workbench.install(app,dist,team.build,team.instance,consent_sha="synthetic-only",native=team)
    origin="http://127.0.0.1:17120"; client=TestClient(app,base_url=origin)
    url="/api/v1/workbench/projects/"+pid
    first=client.get(url); assert first.status_code==200
    assert first.json()["native"]["status"]=="CONNECTED"
    offer=first.json()["native"]["external_window"]
    assert offer["status"]=="NEEDS_CONFIRMATION" and offer["limits"]["logical_turns"]==30
    headers={"Origin":origin,"X-Workbench-Window":str(uuid4()),"Sec-Fetch-Site":"same-origin","Sec-Fetch-Mode":"cors"}
    click={"digest":offer["digest"],"choice_id":str(uuid4())}
    for _ in range(2):
        assert client.post(url+"/external-funding",headers=headers,json=click).status_code==200
    assert client.get(url).json()["native"]["external_window"]["status"]=="APPROVED"
    assert len(confirmed)==2 and len(calls)==4 and not db.list("tasks","project_id",pid)


def test_approval_rejects_concurrent_and_replayed_cancelled_presentations(lab,monkeypatch,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from fastapi import HTTPException
    from services.control_plane import workbench_owner
    db,a,*_=_setup(lab,monkeypatch,tmp_path/"a","approval-a")
    _,b,*_=_setup(lab,monkeypatch,tmp_path/"b","approval-b")
    started,release=Event(),Event()
    prompts=[]
    def deny(*_):
        prompts.append("fixture")
        assert getattr(db._local,"db",None) is None
        started.set()
        assert release.wait(15)
        raise HTTPException(422,"synthetic owner cancellation")
    monkeypatch.setattr(native_bootstrap_meter.windows_consent,"_confirm",deny)
    def act(t,d):
        return t.act(db,SimpleNamespace(action="succeed",digest=d),"synthetic-only")
    ad=a.view(db)["digest"]; bd=b.view(db)["digest"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        primary=pool.submit(act,a,ad)
        try:
            assert started.wait(15)
            with pytest.raises(HTTPException): act(a,ad)
            with pytest.raises(HTTPException,match="already pending"): act(b,bd)
            assert prompts==["fixture"] and workbench_owner._PROMPT.locked()
        finally:
            release.set()
        with pytest.raises(HTTPException,match="cancellation"):
            primary.result(timeout=15)
    with pytest.raises(HTTPException): act(a,ad)
    assert a.view(db)["reason"]=="NEW_LAUNCH_REQUIRED" and prompts==["fixture"]
    assert b.view(db)["bootstrap_status"]=="NO_GRANT" and not workbench_owner._PROMPT.locked()
    assert not db.list("host_capabilities") and not db.list("tasks")
    assert not db.list("settings","setting_id",native_bootstrap_meter._KEY+a.pid)
    # Newly opened service-owned project session produces a new launch/digest.
    # The rejected old digest is not accepted in the new explicit user action.
    _,fresh,*_=_setup(lab,monkeypatch,tmp_path/"fresh","approval-a")
    assert fresh.pid==a.pid and fresh.launch_ref!=a.launch_ref and fresh.view(db)["digest"]!=ad
    with pytest.raises(HTTPException): act(fresh,ad)
    assert len(prompts)==1
    with pytest.raises(HTTPException,match="cancellation"): act(fresh,fresh.view(db)["digest"])
    assert len(prompts)==2


def test_first_paid_sequence_gap_leaves_hold_no_observed_usage_or_next_probe(lab,monkeypatch,tmp_path):
    from fastapi import HTTPException
    from services.control_plane.dsh_private_seat import DshUnavailable,_SeatEvents
    db,team,bank,ids,rows=_setup(lab,monkeypatch,tmp_path,"first-gap")
    calls=[]; confirms=[]
    monkeypatch.setattr(native_bootstrap_meter.windows_consent,"_confirm",lambda *a:confirms.append("fixture"))
    def incomplete(sid,packet,*,sdk_output_tokens,before_send):
        before_send(); calls.append(sid)
        obs=_SeatEvents(sid,"openai-direct","gpt-6.2-astra","max")
        obs.armed=True
        for seq,kind,data in [(12,"turn/start",{"turn":1}),(14,"turn/end",{"turn":1,"reason":{"kind":"completed"}})]:
            obs.observe("session.event",{"sessionId":sid,"event":{"seq":seq,"type":kind,"data":data}})
        pytest.fail("gapped first stream was not fenced")
    monkeypatch.setattr(bank,"_send",incomplete)
    d=team.view(db)["digest"]
    command=SimpleNamespace(action="succeed",digest=d)
    with pytest.raises(DshUnavailable): team.act(db,command,"fixture")
    stat=native_bootstrap_meter.bootstrap_state(db,team)
    assert stat["status"]=="HELD" and [x["status"] for x in stat["indices"]]==["STARTED",*(["UNPROBED"]*3)]
    grant=db.get("settings",native_bootstrap_meter._KEY+team.pid)
    log,=db.list("settings","bootstrap_grant",grant["stamp"])
    assert "input_tokens" not in log and "output_tokens" not in log and log["billed_micros"] is None
    assert not bank.probe_verified(ids[0],"unknown") and not bank.actors
    with pytest.raises(HTTPException):team.act(db,command,"fixture")
    assert calls==ids[:1] and confirms==["fixture"]
    assert db.get("planning_cases",team.pid)["stage"]=="SCOPING" and not db.list("tasks")
