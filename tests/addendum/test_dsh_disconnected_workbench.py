"""Exact HTTP route over loopback, synthetic SDK / owner dialog; no provider, keys or real records."""
from contextlib import contextmanager
import json
import socket
import threading
import time
from types import SimpleNamespace
from urllib.request import urlopen
from uuid import uuid4

import pytest
import uvicorn
from services.control_plane import local_workbench, native_bootstrap_meter, native_direct_meter, native_planning
from services.control_plane import dsh_native_team as sdk, windows_consent, workbench_external_funding as external
from services.control_plane.dsh_sdk_pipe import DshUnavailable
from services.control_plane.main import create_app
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_dsh_cross_component import _setup


@contextmanager
def service(out, build, instance, team):
    app=create_app();local_workbench.install(app,out,build,instance,consent_sha="fixture",native=team)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));sock.listen()
        server=uvicorn.Server(uvicorn.Config(app,log_level="critical",lifespan="off"))
        t=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        t.start()
        try:
            end=time.monotonic()+10
            while not server.started and t.is_alive() and time.monotonic()<end: time.sleep(.01)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/api/v1/workbench/projects/"
        finally:
            server.should_exit=True;t.join(timeout=10)
            assert not t.is_alive()


def get_project(url,pid):
    with urlopen(url+pid,timeout=5) as r:
        assert r.status==200
        return json.load(r)


def test_disconnected_and_restarted_workbench_preserve_original_dsh_hold(lab,monkeypatch,tmp_path):
    from services.control_plane.planning import engineering
    db,team,bank,ids,seats=_setup(lab,monkeypatch,tmp_path,"readonly-history")
    pid=team.pid; calls=[]; prompts=[]
    monkeypatch.setattr(windows_consent,"available",lambda *a:True)
    monkeypatch.setattr(native_bootstrap_meter.windows_consent,"_confirm",lambda *a:prompts.append("synthetic"))
    def transport(sid,packet,*,sdk_output_tokens,before_send):
        before_send();calls.append(sid)
        if packet != sdk._bootstrap_packet():
            seats[0]._pipe.live=lambda:False
            raise DshUnavailable("synthetic interrupted native SDK")
        mid=str(uuid4()); seat=seats[ids.index(sid)]
        seat._confirmed=True;seat._last_mid=mid;seat._last_turn=1
        return sdk.DshReply(mid,{"ready":True},ImportedUsage(ref="dsh:"+mid,source_ref=f"dsh:{sid}:{mid}",
            status="OBSERVED",input_tokens=10,output_tokens=5),native_usage_steps=((f"{sid}:1:1",10,5),))
    monkeypatch.setattr(bank,"_send",transport)
    show=team.view(db)
    team.act(db,SimpleNamespace(action="succeed",digest=show["digest"]),"fixture")
    before=db.get("planning_cases",pid); offer=external.view(db,team,before)
    external.accept(db,team,digest=offer["digest"],choice_id=uuid4(),window=str(uuid4()),consent_sha="fixture")
    with pytest.raises(DshUnavailable):
        native_planning.command(team,{"op":"next"})
    state=db.get("planning_cases",pid); key=state["pending"]
    assert len(calls)==5 and len(prompts)==2 and not bank.live()
    r=db.get("settings",native_direct_meter._row_id(pid,key))
    assert r["kind"]=="planning" and r["phase"]=="STARTED" and "interruption" not in r
    other=engineering.register(db,key="unrelated",goal="Unrelated offline project")["project_id"]
    dist=tmp_path/"web";(dist/"assets").mkdir(parents=True);(dist/"index.html").write_text("<head></head>")

    def snapshot():
        with db.connect() as con:
            events=con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        return (db.get("planning_cases",pid),db.list("settings"),db.list("tasks"),db.list("native_turn_terminals"),events)
    original=snapshot()
    for channel in (team,None):
        with service(dist,team.build,team.instance,channel) as url:
            view=get_project(url,pid)["native"]
            assert view["status"]=="DISCONNECTED"
            hold=view["external_window"]
            assert hold["status"]=="UNSETTLED" and hold["interruption"]["phase"]=="NO_SAVED_DIAGNOSTIC"
            assert hold["interruption"]["provider_outcome"]=="UNKNOWN" and hold["interruption"]["bill_status"]=="PENDING"
            assert "digest" not in hold and "limits" not in hold and "original_usage" not in hold["interruption"]
            assert "external_window" not in get_project(url,other).get("native",{})
        assert snapshot()==original and len(calls)==5 and len(prompts)==2

    # A foreign window, session or booking fingerprint must never be projected,
    # even when the browser's project is valid and the signed grant itself exists.
    with service(dist,team.build,team.instance,None) as url:
        for field in ("direct_window","session","original","project_id"):
            current=db.get("settings",r["setting_id"])
            db.update("settings",r["setting_id"],{field:"foreign-fixture-value"},expected_version=current["version"])
            wrong=snapshot()
            assert "external_window" not in get_project(url,pid)["native"]
            assert snapshot()==wrong
            saved=db.get("settings",r["setting_id"])
            db.update("settings",r["setting_id"],{field:r[field]},expected_version=saved["version"])
        assert get_project(url,pid)["native"]["external_window"]["status"]=="UNSETTLED"

    # Even correct-looking local rows cannot be displayed as owner-approved history
    # following loss of the matching independent, project-scoped approval event.
    grant=db.get("settings",native_direct_meter._OWNER+pid)
    with db.connect() as con:
        con.execute("DELETE FROM events WHERE project_id=? AND event_id=?",(pid,grant["stamp"]))
    changed=snapshot()
    with service(dist,team.build,team.instance,None) as url:
        assert "external_window" not in get_project(url,pid)["native"]
    assert snapshot()==changed and len(calls)==5 and len(prompts)==2
