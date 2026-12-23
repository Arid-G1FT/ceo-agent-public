"""Synthetic transport-level provenance and malformed-scope cases (no vendor or real funds)."""
import pytest
from services.control_plane.dsh_private_seat import DshUnavailable, _SeatEvents

SID = "76008f88-5c8a-4a5b-8c11-bce4ba54b096"
MID = "1f795a2d-1143-4ced-bcfb-032d210940d2"


def receipt(case=None):
    s = _SeatEvents(SID, "openai-direct", "model", "max")
    s.armed = True
    num = 4

    def event(kind, data):
        nonlocal num
        num += 1
        s.observe("session.event", {"sessionId": SID, "event": {"seq":num, "type":kind, "data":data}})

    s.observe("session.status", {"sessionId": SID, "status":"running"})
    event("user/message", {"source": {"kind": "user"}, "role":"user", "id": MID})
    event("turn/start", {"turn": 1})
    event("request/context", {"provider": "openai-direct", "model":"model"})
    if case != "no-header":
        event("request/header", {"header": {"config": {
            "provider":"openai-direct","model":"model","reasoningEffort":"max"},
            **({"tools": [{"name":"shadow-tool"}]} if case == "tool-present" else {})}})
    for i in [1, 2]:
        event("assistant/message", {"turn":1, "step": 1 if case == "repeat-step" else i,
              "usage": None if case == "missing-usage" and i == 1 else {"inputTokens": 5, "outputTokens": 8},
              "message":{"role":"assistant", "content":[{"type":"text","text": (
                  '{"op":"submit","op":"claim"}' if case == "duplicate-json" else '{"action":"claim"}')}]}})
    event("turn/end", {"turn":1, "reason":{"kind":"completed"}})
    s.observe("session.status", {"sessionId": SID, "status":"idle"})
    return s.proposal("1" if case == "spoofed-id" else MID, version="0.0.1")


def test_synthetic_multi_step_usage_is_not_last_step_only():
    value = receipt()
    assert value.session == SID and value.message == MID and value.turn == 1
    assert (value.input_tokens,value.output_tokens,value.provider_cost) == (10,16,None)
    assert value.answer == {"action":"claim"}  # A suggestion, never an applied Kernel effect.


@pytest.mark.parametrize("case", ["no-header","tool-present","repeat-step","missing-usage","duplicate-json","spoofed-id"])
def test_unbound_or_ambiguous_proposal_cannot_leave_adapter(case):
    with pytest.raises(DshUnavailable):
        receipt(case)


@pytest.mark.parametrize("seq,kind", [(12,"step/start"), (11,"config/model"), (11,"subagent/created"),
                                    (11,"sandbox/mode"),(11,"tool/call"),(11,"provider/switch")])
def test_continuity_never_carries_position_through_gaps_or_changes(seq,kind):
    s = _SeatEvents(SID, "openai-direct","model","max")
    s.armed = s.continuous = s.header_seen = s.route = True
    s.last_seq = 10
    with pytest.raises(DshUnavailable):
        s.observe("session.event", {"sessionId": SID,"event":{"seq":seq,"type":kind,"data":{}}})


def test_changed_header_on_continuous_seat_is_not_old_route():
    s = _SeatEvents(SID, "openai-direct","model","max")
    s.armed = s.continuous = s.header_seen = s.route = True
    s.last_seq = 10
    with pytest.raises(DshUnavailable):
        s.observe("session.event", {"sessionId": SID,"event":{"seq":11,"type":"request/header",
                       "data":{"header":{"config":{"model":"other","provider":"openai-direct","reasoningEffort":"max"}}}}})


def test_unrelated_seat_never_inherits_header_or_turn():
    a = _SeatEvents(SID, "openai-direct","model","max")
    a.armed = a.continuous = a.header_seen = a.route = True
    a.last_seq = 10
    b = _SeatEvents("unrelated", "openai-direct","model","max")
    assert not b.header_seen and not b.route and not b.messages and not b.continuous and b.last_seq is None
    with pytest.raises(DshUnavailable):
        a.observe("session.event", {"sessionId": b.sid,"event":{"seq":11,"type":"step/start","data":{}}})


@pytest.mark.parametrize("limit", [None, 32, "64", True])
def test_required_output_bound_needs_exact_native_header(limit):
    s = _SeatEvents(SID, "openai-direct", "model", "max")
    s.armed, s.expected_sdk_output_tokens = True, 64
    with pytest.raises(DshUnavailable):
        s.observe("session.event", {"sessionId":SID, "event":{"seq":1, "type":"request/header",
              "data":{"header":{"config":{"provider":"openai-direct", "model":"model", "reasoningEffort":"max",
                        "maxTokens":limit}}}}})


def test_dsh_private_driver_is_not_a_publicly_claimable_label():
    from types import SimpleNamespace
    from services.control_plane import native_admission
    from services.control_plane.dsh_native_team import DshProjectClient
    fake = SimpleNamespace(client=SimpleNamespace(confirmed=lambda:True, threads={"self":"m"}),
                           live=lambda:True, pid="p", root="self", seat_verifier=native_admission.DSH)
    assert not native_admission.DSH.confirmed(fake)
    assert not native_admission.DSH.matches_roster(fake, [])
    with pytest.raises(Exception, match="private|PRIVATE"):
        native_admission.require_supported_roster([{"identity":{"harness":"dsh"}}],team=fake)
    # Without repository approval even real DSH has no generic unmetered submission route.
    with pytest.raises(Exception, match="original metered"):
        DshProjectClient.turn(None, "any", {})



def test_initially_bound_project_requires_real_session_and_is_not_succession():
    from fastapi import HTTPException
    from services.control_plane import native_admission, planning, native_reconnect
    receipt = {"kind":"INITIAL","method":"WINDOWS_HELLO_INITIAL","seat_source_v1":"dsh","digest":"new"}
    s = {"project_id":"pid","engineering":{"initial_roster":receipt}}
    assert native_admission.original_binding(s["engineering"]) is receipt
    assert native_reconnect.current(s) is receipt
    with pytest.raises(HTTPException, match="verified native planning session"):
        planning.require_session(s,"worker")
    token = planning._session.set(("other-pid","worker","new"))
    try:
        with pytest.raises(HTTPException, match="verified native"):
            planning.require_session(s,"worker")
    finally:
        planning._session.reset(token)
    for bad in [{"succession":None}, {"initial_roster":None},
                {"initial_roster":{**receipt,"seat_source_v1":"codex"}}]:
        with pytest.raises(HTTPException):
            native_admission.original_binding({**s["engineering"],**bad})
    with pytest.raises(HTTPException):
        native_reconnect.current({"engineering": {**s["engineering"],"execution_link":{"method":"WINDOWS_HELLO"}}})


def test_unfunded_boot_is_not_attestation_or_native_authority(monkeypatch):
    from types import SimpleNamespace
    from threading import Lock
    from fastapi import HTTPException
    from services.control_plane.dsh_native_team import DshProjectClient
    bank = object.__new__(DshProjectClient)
    state = {"confirmed":False,"live":True}
    seat = SimpleNamespace(confirmed=lambda:state["confirmed"],_last_mid=MID)
    bank._seats = {SID:seat}
    bank.live = lambda:state["live"]
    bank.actors,bank._probe_receipts,bank._probe_started,bank._probe_lock = {},{},set(),Lock()
    assert not bank.probe_verified(SID,MID)
    attempts=[]
    def send(sid,packet,*,sdk_output_tokens,before_send):
        assert sid == SID and sdk_output_tokens == 32
        assert packet == {"purpose":"PRIVATE_SEAT_ATTESTATION",
                          "response":'Return {"ready":true} only. No tools, no file or project work.'}
        before_send()
        state["confirmed"]=True
        return SimpleNamespace(answer={"ready":True})
    monkeypatch.setattr(bank,"_send",send)
    bank.probe_metered(SID,sdk_output_tokens=32,before_send=lambda:attempts.append("reserved"))
    assert attempts == ["reserved"]
    assert bank.probe_verified(SID,MID)
    assert not bank.probe_verified(SID,"fake") and not bank.probe_verified("other",MID)
    with pytest.raises(HTTPException):
        bank.probe_metered(SID,sdk_output_tokens=32,before_send=lambda:attempts.append("bad"))
    state["live"]=False
    assert not bank.probe_verified(SID,MID)


def test_probe_cannot_retry_unknown_and_cannot_submit_user_packet(monkeypatch):
    from types import SimpleNamespace
    from threading import Lock
    from fastapi import HTTPException
    from services.control_plane.dsh_native_team import DshProjectClient
    bank = object.__new__(DshProjectClient)
    bank._seats = {SID:SimpleNamespace(confirmed=lambda:False)}
    bank.live = lambda:True
    bank.actors,bank._probe_receipts,bank._probe_started,bank._probe_lock={}, {},set(),Lock()
    def lost(*args,**kwargs): raise RuntimeError("lost after sending")
    monkeypatch.setattr(bank,"_send",lost)
    with pytest.raises(TypeError):
        bank.probe_metered(SID,packet={"outside":"scope"},sdk_output_tokens=32,before_send=lambda:None)
    with pytest.raises(RuntimeError,match="lost"):
        bank.probe_metered(SID,sdk_output_tokens=32,before_send=lambda:None)
    with pytest.raises(HTTPException,match="single-use"):
        bank.probe_metered(SID,sdk_output_tokens=32,before_send=lambda:None)
    assert not bank.probe_verified(SID,MID)


def test_file_charter_follows_existing_original_provider_not_requested_label():
    from services.control_plane.native_admission import charter_provider
    from fastapi import HTTPException
    assert charter_provider({"engineering":{}}) == "codex"
    assert charter_provider({"engineering":{"succession":{"digest":"legacy"}}}) == "codex"
    first = {"kind":"INITIAL","method":"WINDOWS_HELLO_INITIAL","seat_source_v1":"dsh","digest":"new"}
    assert charter_provider({"engineering":{"initial_roster":first}}) == "dsh"
    with pytest.raises(HTTPException):
        charter_provider({"engineering":{"initial_roster":first,"succession":{"digest":"legacy"}}})



def test_first_paid_turn_requires_contiguous_native_assistant_usage_even_without_previous_turn():
    # The original service assigns per-session offsets; 12 is only an example.
    for missing in (False,True):
        obs=_SeatEvents(SID,"openai-direct","model","max"); obs.armed=True
        def f(seq,kind,data):
            obs.observe("session.event",{"sessionId":SID,"event":{"seq":seq,"type":kind,"data":data}})
        obs.observe("session.status",{"sessionId":SID,"status":"running"})
        f(12,"turn/start",{"turn":1})
        f(13,"user/message",{"id":MID,"role":"user","source":{"kind":"user"}})
        f(14,"request/context",{"model":"model","provider":"openai-direct"})
        f(15,"request/header",{"header":{"config":{"model":"model","provider":"openai-direct","reasoningEffort":"max"}}})
        def step(n,tokens):
            return {"turn":1,"step":n,"usage":{"inputTokens":tokens,"outputTokens":1},
                    "message":{"role":"assistant","content":[{"type":"text","text":'{"ready":true}'}]}}
        f(16,"assistant/message",step(1,7))
        if missing:
            with pytest.raises(DshUnavailable):
                f(18,"assistant/message",step(3,8))
        else:
            f(17,"assistant/message",step(2,7))
            f(18,"assistant/message",step(3,8))
            f(19,"turn/end",{"turn":1,"reason":{"kind":"completed"}})
            obs.observe("session.status",{"sessionId":SID,"status":"idle"})
            r=obs.proposal(MID,version="0.0.1")
            assert r.answer=={"ready":True} and (r.input_tokens,r.output_tokens)==(22,3)
