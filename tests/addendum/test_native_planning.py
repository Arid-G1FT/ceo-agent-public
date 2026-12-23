"""Native reply and private planning tests. No external services or production approvals."""
from fastapi import HTTPException
import pytest

from services.control_plane import planning
from services.control_plane.planning import engineering
from tests.addendum.plan_case import Pilot


def channel(events):
    from services.control_plane.codex_session import Client
    client = Client.__new__(Client)
    client.threads = {"seat": "gpt-6.2-sol"}
    client.rpc = lambda name, data: {"turn": {"id": "turn"}}
    client.receive = lambda deadline: events.pop(0)
    return client


def event(kind, **params):
    return {"method": kind, "params": {"threadId": "seat", "turnId": "turn", **params}}


def answer():
    return [event("item/completed", item={"type": "agentMessage", "phase": "final_answer", "text": '{"role":"reply"}'}),
            event("thread/tokenUsage/updated", tokenUsage={"last": {"inputTokens": 345, "outputTokens": 70,
                "totalTokens": 415}, "total": {"inputTokens": 345, "outputTokens": 70, "totalTokens": 415}}),
            event("turn/completed", turn={"id": "turn", "status": "completed", "items": []})]


def test_verified_turn_records_measured_usage():
    result = channel(answer()).turn("seat", {"question": "test"})
    assert result.answer == {"role": "reply"} and result.turn == "turn"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (345, 70)


@pytest.mark.parametrize("bad", [
    event("item/completed", threadId="different"), event("item/completed", turnId="old"),
    event("turn/completed", turn={"id": "other", "status": "completed"}),
    event("item/completed", item={"type": "commandExecution"}),
    event("item/completed", item={"type": "webSearch"}),
    event("item/completed", item={"type": "fileChange"}),
    event("turn/completed", turn={"id": "turn", "status": "failed"}),
])
def test_foreign_tool_interrupted_or_mixed_response_rejected(bad):
    with pytest.raises(HTTPException):
        channel([bad, *answer()]).turn("seat", {"question": "test"})


def test_only_final_json_from_one_real_turn_can_act():
    events = answer()
    with pytest.raises(HTTPException):
        channel(events[:1] + events).turn("seat", {})
    result = channel(answer()[::2]).turn("seat", {})
    assert result.usage.status == "UNAVAILABLE" and result.usage.input_tokens is None
    with pytest.raises(HTTPException):
        channel(answer()).turn("other", {})


@pytest.fixture
def focused(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, panel_policy="EVIDENCE_V2")
    p.db = lab.db
    p.pid = engineering.register(p.db, key="consultation", goal="Offline proof")["project_id"]
    engineering.revise(p.db, p.pid, 1, "Limited disclosure")
    p.spec["executors"] = [p.ids["developer"], p.ids["worker"]]
    engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)
    p.do("BASELINE", p.base)
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))
    from services.control_plane.native_planning import session
    state = p.db.get("planning_cases", p.pid)
    state["engineering"]["succession"] = {"digest": "d" * 64, "peer_policy": "ENUM_V1"}
    p.db.put("planning_cases", state, expected_version=state["version"])
    run = p.run
    def operate(action, **args):
        with session(state, args.get("actor")):
            return run(action, **args)
    p.run = operate
    return p


def test_peer_review_under_nonoverlapping_grants_never_self_or_private_material(focused):
    p = focused
    first = p.book("FIRST", "design")
    assert "回放显示漏传" not in str(first)
    public_rule = {"area": "workflow", "method": "isolate", "criterion": "access"}
    assert p.finish(first, p.note(position="private-rule", peer_summary=public_rule, evidence=["rule"]))["accepted"]
    second = p.book("FIRST", "ops")
    assert public_rule not in second["context"].values() and "private-rule" not in str(second)
    public_test = {"area": "testing", "method": "rollback", "criterion": "recovery"}
    assert p.finish(second, p.note(position="private-test", peer_summary=public_test, evidence=["test"]))["accepted"]
    debate = p.book("DEBATE", "design")
    context = debate["context"]
    assert context["own"] != context["target"]
    assert context["options"][context["target"]] == {"peer_summary": public_test}
    assert "private-test" not in str(debate) and "回放显示漏传" not in str(debate)
    assert {s["id"] for s in debate["materials"]} == {"brief", "rule"}


@pytest.fixture
def bound(tmp_path, lab, monkeypatch):
    from services.control_plane import native_team, local_workbench, windows_consent
    from services.control_plane.store import Store
    from tests.addendum.test_engineering_intake import registered
    from tests.addendum.test_native_team import BUILD
    from types import SimpleNamespace
    from uuid import uuid4
    source, pid, spec, adopt = registered(tmp_path, lab)
    db = Store(tmp_path / "target.db")
    adopt(db, source.path, pid)
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    monkeypatch.setenv("CEO_AGENT_DB", str(db.path))
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", BUILD)
    instance = local_workbench.identify(db)
    engineering.revise(db, pid, 1, "Local teaching experiment")
    team = native_team.Controller(None, pid, BUILD, instance, str(uuid4()))
    people = []
    for name in ("current", "m", "w", "r"):
        row = lab.cap(name)
        if name == "current":
            team.root = row["declaration"]["identity"]["provider_session_id"]
        assert db.get("host_capabilities", row["capability_id"]) == row
        people.append(row)
    team.actors = [i["capability_id"] for i in people]
    team.client = SimpleNamespace(confirmed=lambda: True, live=lambda: True, preflight_turn=lambda _: None,
        threads={p["declaration"]["identity"]["provider_session_id"]: p["declaration"]["model"] for p in people[1:]})
    prompt = team.view(db)
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: None)
    team.act(db, native_team.Command(action="succeed", digest=prompt["digest"]), None)
    return db, team


def test_private_root_can_take_own_ticket_not_supply_an_actor_or_usage(bound):
    from services.control_plane.native_planning import command
    db, team = bound
    with pytest.raises(ValueError):
        command(team, {"op": "next", "actor": team.actors[0]})
    work = command(team, {"op": "next"})
    assert work["actor"] == team.actors[0] and work["kind"] == "BASELINE"
    assert "return_to_dot" not in work and command(team, {"op": "next"}) == work
    reply = {"op": "reply", "ticket": work["ticket"], "answer": {
        "summary": "scope", "mechanisms": ["method"], "rationale": "goal", "evidence": ["brief"], "risks": ["test"]}}
    with pytest.raises(ValueError):
        command(team, {**reply, "usage": {"status": "OBSERVED"}})
    assert command(team, reply)["stage"] == "TRIAGE"
    state = db.get("planning_cases", team.pid)
    assert state["budget"]["unmeasured_reserved"] == state["spec"]["budget"]["max_call_tokens"]
    assert not db.list("tasks") and len(state["calls"]) == 1
    assert command(team, reply)["stage"] == "TRIAGE"
    assert command(team, {"op": "next"})["kind"] == "TRIAGE"


def test_unsent_native_planning_releases_budget_without_a_provider_receipt(focused, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from services.control_plane import native_planning, native_team
    from services.control_plane.codex_session import TurnNotStarted
    from tests.addendum.test_native_team import BUILD

    p = focused
    before = p.db.get("planning_cases", p.pid)
    actor = planning.view(p.db, p.pid)["next"]["actor"]
    monkeypatch.setenv("CEO_AGENT_DB", str(p.db.path))
    monkeypatch.setattr(native_planning, "verify", lambda db, team: db.get("planning_cases", p.pid))
    def stop(_seat, _packet):
        raise TurnNotStarted("ACCOUNT_CHANGED")
    # This unit isolates unsent accounting; the installed controller, not a request
    # or a harness name on the fake transport, selects the Codex funding path.
    team = native_team.Controller(None, p.pid, BUILD, "offline-unsent", str(uuid4()))
    team.actors = [actor]
    team.client = SimpleNamespace(preflight_turn=lambda _: None, turn=stop)

    result = native_planning.command(team, {"op": "next"})
    after = p.db.get("planning_cases", p.pid)
    assert result["outcome"] == "NOT_STARTED" and result["failure"] == "ACCOUNT_CHANGED"
    assert after["budget"] == before["budget"] and after["calls"] == before["calls"] and after["pending"] is None


def test_historical_unmarked_codex_receipt_uses_installed_controller(bound):
    from services.control_plane import native_admission, native_planning
    db, team = bound
    state = db.get("planning_cases", team.pid)
    # 'bound' exercises the actual import/adoption and owner-accept code, with
    # offline stand-ins at the OS confirmation and native transport boundaries.
    receipt = state["engineering"]["succession"]
    assert "seat_source_v1" not in receipt and "initial_roster" not in state["engineering"]
    assert native_admission.recorded_driver(receipt) is native_admission.CODEX
    assert native_admission.controller_driver(team) is native_admission.CODEX
    assert native_planning.verify(db, team) == state
    assert db.get("planning_cases", team.pid) == state


@pytest.mark.parametrize("change", ["missing", "foreign-project", "swapped-roles", "dsh-source", "ambiguous"])
def test_original_roster_required_before_planning_can_book(bound, change):
    from services.control_plane import native_planning
    db, team = bound
    state = db.get("planning_cases", team.pid)
    work = state["engineering"]
    receipt = work["succession"]
    if change == "missing":
        del work["succession"]
    elif change == "foreign-project":
        receipt["project_id"] = "different-offline-project"
    elif change == "swapped-roles":
        receipt["roles"][1], receipt["roles"][2] = receipt["roles"][2], receipt["roles"][1]
    elif change == "dsh-source":
        receipt["seat_source_v1"] = "dsh"
    elif change == "ambiguous":
        work["initial_roster"] = dict(receipt)
    db.put("planning_cases", state, expected_version=state["version"])
    before = db.get("planning_cases", team.pid)
    with pytest.raises(HTTPException) as denied:
        native_planning.command(team, {"op": "next"})
    assert denied.value.status_code == 403
    assert db.get("planning_cases", team.pid) == before
    assert not db.list("native_turn_terminals") and not db.list("tasks")


def test_changed_root_or_unloaded_channel_cannot_take_a_ticket(bound):
    from services.control_plane.native_planning import command
    db, team = bound
    root = team.root
    team.root = "different"
    with pytest.raises(HTTPException):
        command(team, {"op": "next"})
    team.root = root
    team.client.confirmed = lambda: False
    with pytest.raises(HTTPException):
        command(team, {"op": "next"})
    assert not db.get("planning_cases", team.pid)["calls"]


def test_existing_succession_without_launch_reference_is_read_only(bound):
    from services.control_plane.native_planning import command
    db, team = bound
    state = db.get("planning_cases", team.pid)
    del state["engineering"]["succession"]["launch_ref"]
    db.put("planning_cases", state, expected_version=state["version"])
    assert team.view(db)["status"] == "DISCONNECTED"
    with pytest.raises(HTTPException):
        command(team, {"op":"next"})
    assert "launch_ref" not in db.get("planning_cases", team.pid)["engineering"]["succession"]


def test_terminal_only_illegal_operation_is_refused_but_charged():
    from services.control_plane.codex_session import TurnFailure
    events = answer()
    events[-1]["params"]["turn"]["items"].append({"type":"webSearch"})
    with pytest.raises(TurnFailure) as failure:
        channel(events).turn("seat", {})
    assert failure.value.usage.input_tokens == 345


def test_owner_request_cannot_steal_a_native_receipt_in_flight(bound):
    import io
    import json
    from services.control_plane.native_planning import serve
    db, team = bound
    team.client.close = lambda: None
    channel = io.BytesIO()
    with team.guard:
        serve(team, io.BytesIO(b'{"op":"next"}\n'), channel)
    assert json.loads(channel.getvalue())["error"] == 409 and not db.get("planning_cases", team.pid)["pending"]


def test_receipt_bound_to_this_launch_not_a_self_reported_thread(bound):
    from services.control_plane.native_planning import command
    db, team = bound
    shown = command(team, {"op":"binding"})
    assert shown["launch_ref"] == db.get("planning_cases", team.pid)["engineering"]["succession"]["launch_ref"]
    team.launch_ref = "second-launch"
    with pytest.raises(HTTPException):
        command(team, {"op":"next"})
    assert not db.get("planning_cases", team.pid)["calls"]


def test_raw_expert_evidence_never_crosses_by_pasting_an_excerpt(focused):
    p = focused
    ticket = p.book("FIRST", "design")
    pasted = p.note(position="proposal", peer_summary="佣金规则已变更", evidence=["rule"])
    assert not p.finish(ticket, pasted)["accepted"]


def test_unconsented_legacy_round_does_not_change_its_note_contract(focused):
    p = focused
    state = p.db.get("planning_cases", p.pid)
    state["engineering"].pop("succession", None)
    p.db.put("planning_cases", state, expected_version=state["version"])
    ticket = p.book("FIRST", "design")
    assert "peer_summary" not in ticket["reply_schema"]["properties"]
    assert p.book("FIRST", "design", p.db.get("planning_cases", p.pid)["calls"][-1]["key"]) == ticket
    assert p.finish(ticket, p.note(evidence=["rule"]))["accepted"]


def test_nonfocused_debate_uses_ordinary_contract():
    from services.control_plane.native_planning import packet
    from services.control_plane.planning.contracts import Debate
    request = packet({"kind": "DEBATE", "context": {}, "reply_schema": Debate.model_json_schema()})
    assert "condition" not in request["json"] and "QUESTION" in request["json"]


def test_invalid_final_after_completion_retains_observed_usage():
    from services.control_plane.codex_session import TurnFailure
    for events in (answer()[1:], answer()[:1] + answer()):
        with pytest.raises(TurnFailure) as failed:
            channel(events).turn("seat", {})
        assert failed.value.usage.status == "OBSERVED" and failed.value.usage.output_tokens == 70


def test_private_objections_and_owner_decision_are_distinct(bound, monkeypatch):
    from services.control_plane import native_planning, workbench_owner, windows_consent
    db, team = bound
    for answer in ({"summary": "scope", "mechanisms": ["method"], "rationale": "goal",
                    "evidence": ["brief"], "risks": ["test"]},
                   {"reason": "SKIP", "question": "none", "rationale": "no conflict",
                    "evidence": ["brief"], "invites": []}):
        work = native_planning.command(team, {"op": "next"})
        native_planning.command(team, {"op": "reply", "ticket": work["ticket"], "answer": answer})
    state = db.get("planning_cases", team.pid)
    state["blockers"] = [dict(id=k, issue=k, detail="please verify", evidence=["brief"], reopen="new scope")
                         for k in ("FACT", "CEO")]
    db.put("planning_cases", state, expected_version=state["version"])
    view = native_planning.command(team, {"op": "next"})
    assert view["unresolved"] == ["FACT", "CEO"] and len(view["objections"]) == 2
    def resolve(key):
        return native_planning.command(team, {"op": "resolve", "answer": {
            "objection": key, "evidence": ["brief"], "rationale": "original material"}})
    assert resolve("FACT")["remaining"] == ["CEO"]
    with pytest.raises(HTTPException):
        resolve("CEO")
    calls = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: calls.append(1))
    action = workbench_owner.Objection(objection="CEO", rationale="decision", version=db.get(
        "planning_cases", team.pid)["version"])
    assert workbench_owner.resolve(db, team, action, None)["remaining"] == []
    assert calls == [1] and native_planning.command(team, {"op": "next"})["kind"] == "PROPOSE"
    with pytest.raises(HTTPException):
        workbench_owner.resolve(db, team, action, None)
    assert calls == [1] and not db.list("tasks")


def test_launcher_keeps_kernel_stderr_off_the_session_pipe(tmp_path, monkeypatch):
    import io
    import sys
    import subprocess
    from types import SimpleNamespace
    from scripts.local_kernel import desktop
    class Input(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr(sys, "stdin", Input("detach\n"))
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic-test")
    called = []
    def launch(cmd, **kw):
        called.append(cmd)
        assert "--service-log" not in cmd and kw["stderr"].writable()
        kw["stderr"].write(b"server only")
        return SimpleNamespace(pid=99, stdin=io.BytesIO(), stdout=io.BytesIO())
    monkeypatch.setattr(subprocess, "Popen", launch)
    log = tmp_path / "session.log"
    args = ["--service-log", str(log), "--native-sha256", "a" * 64]
    desktop(args)
    assert log.read_bytes() == b"server only"
    with pytest.raises(FileExistsError):
        desktop(args)
    assert len(called) == 1


@pytest.mark.parametrize("loss", ["after_review", "before_confirm", "during_confirm", "verified_experiment"])
def test_reviewer_uses_actual_registered_thread_and_never_client_reply(bound, loss, monkeypatch):
    from services.control_plane.native_planning import command
    from services.control_plane.codex_session import Reply
    from services.control_plane.planning.contracts import ImportedUsage
    db, team = bound
    pid = team.pid
    def complete(answer):
        work = command(team, {"op": "next"})
        return command(team, {"op": "reply", "ticket": work["ticket"], "answer": answer})
    assert complete({"summary": "scope", "mechanisms": ["method"], "rationale": "goal",
                     "evidence": ["brief"], "risks": ["test"]})["accepted"]
    assert complete({"reason": "SKIP", "question": "none", "rationale": "enough", "evidence": ["brief"],
                     "invites": []})["accepted"]
    evidence = ["brief"]
    if loss == "verified_experiment":
        from services.control_plane import workbench_owner
        case = db.get("planning_cases", pid)
        case["blockers"] = [dict(id="trial", issue="TEST", detail="test", evidence=["brief"], reopen="run")]
        changed = db.put("planning_cases", case, expected_version=case["version"])
        decision = workbench_owner.Objection(version=changed["version"], objection="trial", rationale="test run record")
        workbench_owner.resolve(db, team, decision, None)
        current = db.get("planning_cases", pid)
        evidence = [current["blockers"][0]["resolution"]["experiment"]["id"]]
        assert evidence[0] not in {row["id"] for row in planning.sources(current, team.actors[1])}
    nodes = []
    for name, profile, parent in [("root","router",None), ("m","project_manager","root"),
                                  ("w","workflow_worker","m")]:
        nodes.append(dict(key=name, profile=profile, parent=parent, title=name, mission="local", reason="scope",
                          budget={"requests": 2, "tokens": 1000}, permissions=["text", "files"]))
    tasks = [dict(key="m", node="m", title="plan", description="instructions", charter={"tools": ["text"]}),
             dict(key="w", node="w", title="site", description="implement", dependencies=["m"],
                  charter=dict(harness="codex", tools=["text", "files"], write=["site"],
                      require=["native_files", "native_tools", "native_network"]))]
    assignments = {k: dict(receiver=v, directions=[], handoff="instructions", continuing=False)
                   for k, v in zip(("m", "w"), team.actors[1:3])}
    assert complete(dict(plan={"nodes": nodes, "tasks": tasks}, assignments=assignments, decisions={},
        expected_gain="ok", experiment="test", risks=["scope"], ask="verify", evidence=evidence))["accepted"]
    calls = []
    def turn(key, payload):
        calls.append(key)
        state = db.get("planning_cases", pid)
        assert state["pending"] and state["stage"] == "REVIEW_PLAN"
        assert "instructions" in str(payload) and evidence[0] in {m["id"] for m in payload["materials"]}
        with pytest.raises(HTTPException):
            command(team, {"op":"reply", "ticket": state["pending"], "answer": {}})
        if loss == "after_review":
            team.client.live = lambda: False
        return Reply("review-turn", {"proposal": state["proposal"], "verdict": "ACCEPT",
            "originals_verified": True, "boundary_verified": True, "budget_verified": True,
            "reason": "within scope", "evidence": evidence}, ImportedUsage(status="OBSERVED",
                input_tokens=300, output_tokens=100, source_ref="test", ref="review-turn"))
    team.client.turn = turn
    receipt = command(team, {"op": "next"})
    if loss == "after_review":
        assert not receipt["accepted"]
        state = db.get("planning_cases", pid)
        assert not state["pending"] and state["budget"]["tokens"] == 400
        return
    assert receipt["stage"] == "AWAITING_APPROVAL"
    state = db.get("planning_cases", pid)
    assert calls == ["session-r"] and state["budget"]["tokens"] == 400 and not db.list("tasks")
    assert command(team, {"op":"next"})["stage"] == "AWAITING_APPROVAL" and calls == ["session-r"]
    from services.control_plane import workbench_owner, governance
    from packages.contracts.schemas import now
    from datetime import timedelta
    governance.attest(db, team.actors[2], {key: "a" * 64 for key in governance.NATIVE[:3]},
                      now() + timedelta(minutes=5), team.build)
    view = workbench_owner.preview(db, pid, team.build, team.instance)
    confirm = workbench_owner.Action(action="approve", digest=view["digest"])
    prompts = []
    def interrupted(*args):
        prompts.append(1)
        team.client.live = lambda: False
    if loss == "before_confirm":
        team.client.live = lambda: False
    monkeypatch.setattr(workbench_owner, "verify_owner", interrupted)
    with pytest.raises(HTTPException):
        workbench_owner.decide(db, pid, team.build, team.instance, confirm, native=team)
    assert prompts == ([] if loss == "before_confirm" else [1])
    assert not db.list("tasks") and not db.get("planning_cases", pid)["engineering"].get("receipt")


def test_native_channel_needs_pipes_and_handles_eof(tmp_path, bound):
    import io
    import os
    import json
    from scripts.local_kernel import validate_streams
    from services.control_plane.native_planning import serve
    db, team = bound
    with (tmp_path / "stale-commands").open("w+b") as file:
        with pytest.raises(RuntimeError):
            validate_streams(file, file)
    r, w = os.pipe()
    with os.fdopen(r, "rb") as a, os.fdopen(w, "wb") as b:
        validate_streams(a, b)
    output = io.BytesIO()
    team.client.close = lambda: None
    serve(team, io.BytesIO(b'{"op":"reply","actor":"OWNER"}\n{"op":"next"}\n'), output)
    invalid, valid = map(json.loads, output.getvalue().splitlines())
    assert invalid["error"] == 422 and valid["result"]["kind"] == "BASELINE"
    assert team.closed and not db.list("tasks")


def test_connected_roles_do_not_hide_when_service_starts_without_controller(bound, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app
    from services.control_plane import local_workbench
    db, team = bound
    dist = tmp_path / "release"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, team.build, team.instance)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    info = client.get("/api/v1/workbench/projects/" + team.pid).json()
    assert info["native"]["status"] == "DISCONNECTED" and info["native"]["verified_at"]
    assert info["reason"] == "NATIVE_DISCONNECTED"


def test_non_desktop_requests_cannot_launch_private_coordinator(monkeypatch):
    from scripts.local_kernel import desktop
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    with pytest.raises(RuntimeError, match="desktop"):
        desktop([])


def test_observed_terminal_failure_retains_usage():
    from services.control_plane.codex_session import TurnFailure
    events = answer()
    events[-1]["params"]["turn"]["status"] = "failed"
    with pytest.raises(TurnFailure) as failed:
        channel(events).turn("seat", {})
    assert failed.value.usage.status == "OBSERVED" and failed.value.usage.input_tokens == 345


def test_changed_planning_grant_cannot_start_a_turn(bound):
    from services.control_plane.native_planning import command
    db, team = bound
    state = db.get("planning_cases", team.pid)
    state["spec"]["materials"][0]["summary"] = "Unauthorised change"
    db.put("planning_cases", state, expected_version=state["version"])
    with pytest.raises(HTTPException):
        command(team, {"op": "next"})
    assert not db.get("planning_cases", team.pid)["calls"]
