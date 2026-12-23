"""Synthetic control-plane unit tests on real isolated SQLite. No Hello, DSH, or model is invoked."""
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
import pytest
from fastapi import HTTPException
from packages.contracts.schemas import now
from services.control_plane import meter, native_admission, native_direct_meter as money, native_planning
from services.control_plane.codex_session import Reply, TurnNotStarted
from services.control_plane.host_common import fingerprint
from services.control_plane.native_original_binding import original_binding
from services.control_plane.planning.contracts import ImportedUsage
from services.control_plane.store import Store


@dataclass(frozen=True)
class SyntheticReply(Reply):
    native_usage_steps: tuple = ()


def observed(sid="w1", turn="m1", steps=None):
    usage = ImportedUsage(ref="dsh:" + turn, status="OBSERVED", source_ref=f"dsh:{sid}:{turn}",
                          input_tokens=19, output_tokens=2)
    return SyntheticReply(turn, {}, usage, native_usage_steps=steps if steps is not None else
                          ((sid + ":t1:0", 4, 1), (sid + ":t1:1", 15, 1)))


@pytest.fixture
def kit(tmp_path, monkeypatch):
    db = Store(tmp_path / "alpha.sqlite")
    driver = SimpleNamespace(harness="dsh", confirmed=lambda team: True)
    monkeypatch.setattr(native_admission, "_DRIVERS", MappingProxyType({"dsh":driver, "codex":native_admission.CODEX}))
    calls = []
    pin = dict(executable="e"*64, archive="a"*64, overlay="c"*64, api_origin="https://api.openai.com")
    bank = SimpleNamespace(funding_route=lambda s:money.ROUTE, sdk_output_limit=lambda s:512,
                           control_evidence=lambda s:dict(pin), turn_metered=lambda *a,**kw:None)
    actors = []
    for sid in ("r1","w1","r2"):
        who = dict(harness="dsh", provider_session_id=sid, agent_id="a"+sid)
        actor = fingerprint(who)
        db.insert("host_capabilities",dict(capability_id=actor,declaration=dict(identity=who)))
        actors.append(actor)
    team = SimpleNamespace(pid="p", instance="i", build="abc",launch_ref="L", client=bank,
                           seat_verifier=driver, actors=actors, direct_external_project_id="p")
    db.insert("planning_cases",dict(project_id="p", authorization="g", engineering={"execution":[]},
              spec={"expires_at":(now()+timedelta(hours=3)).isoformat()}))
    monkeypatch.setattr(native_planning, "bound_roster", lambda db,team: db.get("planning_cases",team.pid))
    monkeypatch.setattr(money.planning,"live",lambda db,s:None)
    monkeypatch.setattr(money.windows_consent,"_confirm",lambda *args:calls.append(args))
    return db,team,pin,calls, dict(logical_turns=2,sdk_output_tokens=512,expires_at=(now()+timedelta(hours=1)).isoformat())


def grant(k):
    db,t,_,_,args=k
    show=money.preview(db,t,**args)
    receipt=money.approve(db,t,**args,digest=show["digest"],consent_sha="fixture")
    assert show==receipt
    return show


def book(k, key="k", sid="w1", pkt=None, kind="execution"):
    db,t,_,_,_=k
    actor=t.actors[("r1","w1","r2").index(sid)]; pkt=pkt or {"test":"logical turn"}
    with db.transaction():
        s=db.get("planning_cases","p")
        s["engineering"]["execution"].append(dict(key=key, actor=actor,status="RESERVED",prompt=fingerprint(pkt)))
        db.put("planning_cases",s,expected_version=s["version"])
        money.reserve(db,t,actor,sid,pkt,key,kind)
    return pkt


def send(k, key, pkt, result, sid="w1"):
    db,t,_,_,_=k
    def active(sid, packet, *, sdk_output_tokens, before_send):
        assert sdk_output_tokens==512
        before_send()
        return result
    t.client.turn_metered = active
    return money.turn(db,t,key,sid,pkt)


def row(k,key="k"):
    return k[0].get("settings",money._row_id("p",key))


def test_exact_owner_route_replay_and_known_native_steps_not_price(kit):
    db,t,_,calls,_=kit; receipt=grant(kit); grant(kit)
    assert len(calls)==1 and len(receipt["seats"])==3 and receipt["external_spend_limit"] is None
    assert "总 token" in calls[0][-1] and receipt["api_origin"]=="https://api.openai.com"
    pkt=book(kit)
    send(kit,"k",pkt,observed())
    r=row(kit)
    assert (r["phase"],r["input_tokens"],r["output_tokens"],r["cost_status"],r["billed_micros"])==("OBSERVED",19,2,"PENDING",None)
    assert [s[1:] for s in r["usage_steps"]]==[[4,1],[15,1]]
    with pytest.raises(HTTPException):
        money.start_for_transport(db,t,"k","w1",pkt)
    assert len(db.list("settings","direct_window",receipt["digest"]))==1


@pytest.mark.parametrize("fault",["no_grant","no_hello","wrong_digest","ordinary_window","bad_host",
                                  "wrong_origin","wrong_cap","wrong_route","bad_window","excess_ttl"])
def test_never_charge_on_missing_or_mismatched_prerequisite(kit,monkeypatch,fault):
    db,t,pin,calls,args=kit
    if fault=="no_grant":
        with pytest.raises(HTTPException): book(kit)
        assert not db.get("planning_cases","p")["engineering"]["execution"]
        return
    if fault=="no_hello":
        def cancel(*_): raise HTTPException(403,"owner declined")
        monkeypatch.setattr(money.windows_consent,"_confirm",cancel)
    elif fault=="wrong_digest":
        with pytest.raises(HTTPException): money.approve(db,t,**args,digest="unseen",consent_sha="fixture")
        assert not calls
        return
    elif fault=="ordinary_window": db.insert("settings",dict(setting_id=meter._WINDOW,project_id="p",enabled=True))
    elif fault=="bad_host": t.direct_external_project_id="q"
    elif fault=="wrong_origin": pin.update(api_origin="https://example.invalid")
    elif fault=="wrong_cap": t.client.sdk_output_limit=lambda s:513
    elif fault=="wrong_route": t.client.funding_route=lambda s:("personal","other","max")
    elif fault=="bad_window": args["sdk_output_tokens"]=0
    elif fault=="excess_ttl": args["expires_at"]=(now()+timedelta(days=2)).isoformat()
    with pytest.raises(HTTPException): grant(kit)
    assert not db.list("settings","setting_id",money._OWNER+"p")


@pytest.mark.parametrize("fault",["lost_grant","foreign_sid","wrong_packet","stale_version","expired","route_changed","new_source"])
def test_no_transport_on_expiry_or_rebinding(kit,monkeypatch,fault):
    db,t,pin,_,args=kit; g=grant(kit); pkt=book(kit); sid="w1"
    if fault=="lost_grant":
        with db.connect() as con: con.execute("DELETE FROM events WHERE project_id='p'")
    elif fault=="foreign_sid": sid="r2"
    elif fault=="wrong_packet": pkt={"bad":1}
    elif fault=="stale_version":
        old=db.get("planning_cases","p"); db.put("planning_cases",old,expected_version=old["version"])
    elif fault=="expired": monkeypatch.setattr(money,"now",lambda:now()+timedelta(hours=2))
    elif fault=="route_changed": t.client.funding_route=lambda s:("openai-direct","different","max")
    elif fault=="new_source": pin.update(archive="b"*64)
    with pytest.raises(HTTPException): money.start_for_transport(db,t,"k",sid,pkt)
    assert row(kit)["phase"]=="QUEUED" and g["external_cost_status"]=="PENDING"


@pytest.mark.parametrize("why",["wrong_session","steps_missing","duplicate","foreign_step","mismatch","preflight_uncertain"])
def test_unverified_or_incomplete_usage_holds_next_charge(kit,why):
    db,t,*_=kit; grant(kit); pkt=book(kit)
    result=observed()
    if why=="wrong_session": result=observed("r2")
    elif why=="steps_missing": result=observed(steps=())
    elif why=="duplicate": result=observed(steps=(("w1:t1:1",4,1),("w1:t1:1",15,1)))
    elif why=="foreign_step": result=observed(steps=(("r2:t1:1",19,2),))
    elif why=="mismatch": result=observed(steps=(("w1:t1:1",18,2),))
    if why=="preflight_uncertain":
        def ambiguous(s,p,*,before_send,**kw):
            before_send()
            raise TurnNotStarted("CONNECTION_UNAVAILABLE")
        t.client.turn_metered=ambiguous
    with pytest.raises(HTTPException):
        if why=="preflight_uncertain": money.turn(db,t,"k","w1",pkt)
        else: send(kit,"k",pkt,result)
    assert row(kit)["phase"]=="STARTED" and row(kit)["billed_micros"] is None
    with pytest.raises(HTTPException): book(kit,"k2")


def test_verified_never_sent_releases_only_logical_slot(kit):
    db,t,*_=kit; grant(kit); pkt=book(kit)
    def fail(*a,**kw): raise TurnNotStarted("CONNECTION_UNAVAILABLE")
    t.client.turn_metered=fail
    with pytest.raises(TurnNotStarted): money.turn(db,t,"k","w1",pkt)
    assert row(kit)["phase"]=="NEVER_SENT"
    p2=book(kit,"k2","r1")
    send(kit,"k2",p2,observed("r1"),sid="r1")


def test_window_unrenewable_and_replay_never_double_counts_native_steps(kit):
    db,t,pin,calls,args=kit; grant(kit); pkt=book(kit); send(kit,"k",pkt,observed())
    with pytest.raises(HTTPException): book(kit,"k")
    p2=book(kit,"k2")
    with pytest.raises(HTTPException): send(kit,"k2",p2,observed(turn="different"))
    assert row(kit,"k2")["phase"]=="STARTED"
    args["logical_turns"]=3
    with pytest.raises(HTTPException): grant(kit)
    assert len(calls)==1


def test_spent_logical_seats_not_provider_calls(kit):
    db,t,pin,calls,args=kit; args["logical_turns"]=1; grant(kit)
    pkt=book(kit); send(kit,"k",pkt,observed())
    with pytest.raises(HTTPException): book(kit,"k2")
    assert money._verified_window(db,t)["provider_api_request_limit"] is None


@pytest.mark.parametrize("op",["reply","observe","resolve","message","iteration"])
def test_dsh_caller_cannot_impersonate_native_root(kit,monkeypatch,op):
    db,t,*_=kit
    monkeypatch.setattr(native_planning,"Store",lambda:db)
    with pytest.raises(HTTPException) as e: native_planning.command(t,{"op":op,"answer":{}})
    assert e.value.status_code==403


def test_dot_designation_not_converted_to_a_native_decision():
    with pytest.raises(HTTPException): money.planning_payload({"return_to_dot":{"name":"dot"}})


def test_initial_binding_is_distinct_from_succession():
    trusted=dict(digest="d",kind="INITIAL",method="WINDOWS_HELLO_INITIAL",seat_source_v1="dsh")
    assert original_binding({"initial_roster":trusted})==trusted and original_binding({}) is None
    assert original_binding({"succession":{"digest":"old"}})=={"digest":"old"}
    for altered in [{**trusted,"kind":"RECOVERED"},{**trusted,"seat_source_v1":"codex"},None,{}]:
        with pytest.raises(HTTPException): original_binding({"initial_roster":altered})
    with pytest.raises(HTTPException): original_binding({"succession":{}, "initial_roster":trusted})


@pytest.fixture
def startup(kit,monkeypatch):
    from services.control_plane import native_bootstrap_meter as boot
    db,t,pin,calls,terms=kit
    # Separate initial project with NO existing planning or authority.
    with db.connect() as con: con.execute("DELETE FROM planning_cases WHERE id='p'")
    db.insert("projects",dict(project_id="p", status="DRAFT", scope="original real-sized project surrogate"))
    db.insert("planning_cases",dict(project_id="p",stage="SCOPING",calls=[],bindings={},pending=None,engineering={}))
    intent={"digest":"b"*64,"scope":"the original synthetic planning scope","not_implementation":True}
    monkeypatch.setattr(boot,"_intent",lambda db,t:dict(intent))
    roles=[dict(sid=sid,role=role,provider=money.ROUTE[0],model=money.ROUTE[1],effort=money.ROUTE[2],
                sdk_output_tokens=512,startup_receipt=fingerprint(["boot",sid]),**pin)
           for sid,role in (("r1","ROOT"),("w1","WORKER"),("r2","REVIEWER"))]
    t.bootstrap_manifest=lambda:dict(project_id=t.pid,revision=1,instance=t.instance,build=t.build,
                                     launch_ref=t.launch_ref,roles=[dict(x) for x in roles])
    outputs=[]
    def probe(sid,*,before_send,sdk_output_tokens):
        assert sdk_output_tokens==512
        before_send(); outputs.append(sid)
        reply=observed(sid,turn="m-"+sid)
        return SyntheticReply(reply.turn,{"ready":True},reply.usage,native_usage_steps=reply.native_usage_steps)
    t.client.probe_metered=probe
    t.client.probe_verified=lambda sid,mid:(sid in outputs and mid=="m-"+sid)
    return boot, t, db, roles, intent, outputs, terms["expires_at"], calls


def bootapprove(k):
    b,t,db,_,_,_,expires,_=k
    shown=b.preview(db,t,expires_at=expires)
    return b.approve(db,t,expires_at=expires,digest=shown["digest"],consent_sha="fixture")


def test_initial_owner_decision_fixed_probes_and_single_use_planning_only(startup):
    b,t,db,_,intent,seen,_,checks=startup
    assert b.bootstrap_state(db,t)["status"]=="NO_GRANT"
    bound=bootapprove(startup); assert bootapprove(startup)==bound and len(checks)==1
    assert "不批准实施" in checks[0][-1] and intent["scope"] in checks[0][-1]
    for i in range(3):
        assert b.probe(db,t,i)["billed_micros"] is None
        with pytest.raises(HTTPException): b.probe(db,t,i)
    assert len(seen)==3 and b.bootstrap_state(db,t)["status"]=="ALL_OBSERVED"
    with pytest.raises(HTTPException): b.consume_initial(db,t,intent_digest=intent["digest"])
    with pytest.raises(RuntimeError),db.transaction():
        b.consume_initial(db,t,intent_digest=intent["digest"])
        raise RuntimeError("simulate planning registration rollback")
    with db.transaction(): result=b.consume_initial(db,t,intent_digest=intent["digest"])
    assert result["digest"]==bound["digest"] and b.bootstrap_state(db,t)["status"]=="CONSUMED"
    with pytest.raises(HTTPException),db.transaction(): b.consume_initial(db,t,intent_digest=intent["digest"])
    assert db.get("planning_cases","p")["stage"]=="SCOPING" and not db.list("tasks") and not db.list("attempts")
    assert not db.list("settings","setting_id",money._OWNER+t.pid)


@pytest.mark.parametrize("fault",["absent","changed_scope","changed_session","wrong_provider","old_seat_proof",
                                  "stale_rev","changed_origin","expired","false_ready","no_bill_steps",
                                  "no_callback","uncertain_after_start","lost_receipt","missing_verified_mid"])
def test_bootstrap_cannot_promote_unverified_seats_or_expand_scope(startup,monkeypatch,fault):
    b,t,db,roles,intent,seen,expires,checks=startup
    if fault=="absent":
        with pytest.raises(HTTPException): b.probe(db,t,0)
        assert not seen
        return
    g=bootapprove(startup)
    if fault=="changed_scope": intent.update(scope="expanded",digest="c"*64)
    elif fault=="changed_session": roles[0]["sid"]="other"
    elif fault=="wrong_provider": roles[1]["provider"]="codex"
    elif fault=="old_seat_proof": roles[0]["startup_receipt"]=fingerprint("different")
    elif fault=="stale_rev": db.update("projects",t.pid,{"scope":"changed"},expected_version=1)
    elif fault=="changed_origin": roles[0]["api_origin"]="https://example.invalid"
    elif fault=="expired": monkeypatch.setattr(b,"now",lambda:now()+timedelta(hours=2))
    elif fault=="lost_receipt":
        with db.connect() as con: con.execute("DELETE FROM events WHERE project_id='p'")
    elif fault=="missing_verified_mid":
        for i in range(3): b.probe(db,t,i)
        t.client.probe_verified=lambda sid,mid:mid=="wrong"  # accepted step totals are not physical-seat admission
        with pytest.raises(HTTPException),db.transaction(): b.consume_initial(db,t,intent_digest=intent["digest"])
        return
    elif fault in {"false_ready","no_bill_steps","no_callback","uncertain_after_start"}:
        def unsuitable(sid,*,sdk_output_tokens,before_send):
            if fault!="no_callback": before_send()
            if fault=="uncertain_after_start": raise TurnNotStarted("CONNECTION_UNAVAILABLE")
            r=observed(sid)
            return SyntheticReply(r.turn,{"ready":fault!="false_ready"},r.usage,
                                  native_usage_steps=() if fault=="no_bill_steps" else r.native_usage_steps)
        t.client.probe_metered=unsuitable
    with pytest.raises(HTTPException): b.probe(db,t,0)
    with pytest.raises(HTTPException),db.transaction(): b.consume_initial(db,t,intent_digest=intent["digest"])
    assert db.get("planning_cases","p")["stage"]=="SCOPING" and not seen
    assert b.bootstrap_state(db,t)["status"] in {"EXPIRED_OR_CHANGED","HELD"}


def test_native_planner_hash_binds_the_actual_packet(kit,monkeypatch):
    db,t,_,_,_=kit; grant(kit)
    actor=t.actors[0]; key="plan-ticket"; raw=dict(kind="TRIAGE",actor=actor,ticket=key,reply_schema={},scope="alpha")
    s=db.get("planning_cases","p"); s.update(pending=key,calls=[dict(actor=actor,ticket=key,input_hash=fingerprint(raw))])
    db.put("planning_cases",s,expected_version=s["version"])
    monkeypatch.setattr(money.planning,"packet",lambda db,state,call:dict(raw))
    p=money.planning_payload(raw)
    with pytest.raises(HTTPException),db.transaction(): money.reserve(db,t,actor,"r1",{**p,"scope":"changed"},key,"planning")
    with db.transaction(): money.reserve(db,t,actor,"r1",p,key,"planning")
    send(kit,key,p,observed("r1"),sid="r1")
    assert row(kit,key)["phase"]=="OBSERVED"

@pytest.mark.parametrize("mutation",["old_grant","old_calls","wrong_initial_revision","unregistered","active",
                                    "task_exists","old_attempt"])
def test_probe_requires_exact_unapproved_registered_placeholder(startup,mutation):
    b,t,db,_,_,_,_,_=startup
    if mutation=="unregistered":
        with db.connect() as con: con.execute("DELETE FROM planning_cases WHERE id='p'")
    elif mutation in {"old_grant","old_calls","active","wrong_initial_revision"}:
        changes={"old_grant":{"authorization":"old"},"old_calls":{"calls":[{"ticket":"old"}]},
                 "active":{"stage":"ACTIVE"},"wrong_initial_revision":{}}[mutation]
        db.update("planning_cases","p",changes,expected_version=1)
    elif mutation=="old_attempt":
        db.insert("attempts",dict(project_id="p",attempt_id="existing"))
    elif mutation=="task_exists":
        db.insert("tasks",dict(project_id="p",task_id="existing"))
    with pytest.raises(HTTPException): bootapprove(startup)
    assert not db.list("settings","setting_id",b._KEY+"p")
