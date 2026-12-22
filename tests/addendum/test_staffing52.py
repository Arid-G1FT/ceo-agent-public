from copy import deepcopy
from datetime import timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from packages.contracts.schemas import now
from services.control_plane import governance, native_team
from services.control_plane.host_common import fingerprint
from services.control_plane.planning import engineering, staffing, staffing_evidence
from tests.addendum.test_reviewed_dispatch import BUILD, approve, pilot, verified, view


def profile(**kw):
    return staffing.Profile.model_validate(dict(dict(task_family="web", size="small", independent_units=1,
        max_workers=1, tools=["text", "files"], risk="normal", model_version="test-model"), **kw))


def observations(**kw):
    return [dict(dict(first_pass=True, interrupted=False, defects=0, rework=0, interventions=0,
                      unattended=True, start=f"2026-11-0{i}", end=f"2026-11-0{i}"), **kw) for i in range(1, 4)]


def test_comparable_quality_first_not_model_name_or_parallel_quota():
    task = profile(size="medium", independent_units=3, max_workers=3)
    assert staffing.choose(task, [])["mode"] == "parallel"
    assert staffing.choose(task, observations()[:1])["uncertainty"] == "insufficient_evidence"
    good = staffing.choose(task, observations())
    assert good["mode"] == "solo" and good["roles"]["managers"] == 0 and good["roles"]["reviewers"] == 1
    assert good["cases"] == 3 and good["until"] == "2026-11-03" and len(good["alternatives"]) == 3
    weak = staffing.choose(task, observations(rework=1, first_pass=False))
    assert weak["mode"] != "solo" and weak["uncertainty"] == "quality_degraded"
    assert staffing.choose(profile(model_version="SUPERIOR"), [])["uncertainty"] == "insufficient_evidence"
    assert staffing.choose(profile(), [])["mode"] == "solo"


@pytest.mark.parametrize("data", [dict(risk="high"), dict(specialties=["UI", "API", "quality"])])
def test_hard_risk_and_owner_specialties_precede_savings(data):
    advice = staffing.choose(profile(**data), observations())
    assert advice["mode"] == "specialists" and advice["roles"]["reviewers"] == 1
    with pytest.raises(HTTPException):
        staffing.choose(profile(preference="solo", **data), observations())


def test_owner_choice_respects_tool_dependency_and_seat_boundaries():
    assert staffing.choose(profile(preference="specialists"), observations())["selection"] == "owner"
    with pytest.raises(HTTPException):
        staffing.choose(profile(preference="parallel"), [])
    with pytest.raises(ValidationError):
        profile(tools=["files", "files"])
    with pytest.raises(ValidationError):
        profile(fake_success_rate=100)


def test_old_roster_bytes_unchanged_and_legacy_single_worker_rejected(pilot):
    p = pilot
    old = dict(p.spec, executors=[p.ids["worker"]])
    with pytest.raises(HTTPException):
        engineering.begin(p.db, p.pid, p.ids["lead"], 2, old)
    assert len(native_team.role_names(p.spec)) == 4
    assert "staffing" not in native_team.Brief.model_validate(p.spec).model_dump(mode="json")


def solo_plan(p, **facts):
    p.spec.update(executors=[p.ids["worker"]], staffing=profile(**facts).model_dump(mode="json"))
    engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)
    p.do("BASELINE", p.base)
    p.do("TRIAGE", p.triage())
    reply = p.proposal(("worker",))
    worker = reply["plan"]["nodes"][0]
    root = {**worker, "key": "root", "profile": "router", "permissions": ["text", "files"]}
    reply["plan"]["nodes"].insert(0, root)
    worker.update(parent="root", permissions=["text", "files"])
    reply["plan"]["tasks"][0]["charter"].update(harness="codex", tools=["text", "files"], write=["site"],
            require=["native_files", "native_tools", "native_network"])
    return reply


def test_real_planning_path_one_executor_separate_review_and_single_signed_order(pilot, monkeypatch):
    p = pilot
    reply = solo_plan(p)
    state = p.db.get("planning_cases", p.pid)
    assert state["engineering"]["staffing_advice"]["roles"]["managers"] == 0
    assert len(native_team.role_names(state["spec"])) == 3
    assert not p.db.list("tasks")
    p.do("PROPOSE", reply)
    with pytest.raises(HTTPException):
        p.book("REVIEW_PLAN", "worker")
    assert p.review_plan()["accepted"]
    assert view(p)["blocked"] and not p.db.list("tasks")
    governance.attest(p.db, p.ids["worker"], {k: fingerprint(k) for k in
        ("native_files", "native_tools", "native_network")}, now() + timedelta(hours=1), BUILD)
    verified(monkeypatch, lambda *a: None)
    approve(p, view(p))
    orders = p.db.list("tasks", "project_id", p.pid)
    assert len(orders) == 1 and orders[0]["charter_spec"]["write"] == ["site"]
    with pytest.raises(HTTPException):
        staffing_evidence.set_preference(p.db, p.pid, staffing_evidence.Preference(version=2, mode="parallel"))
    assert p.db.list("tasks", "project_id", p.pid) == orders


@pytest.mark.parametrize("bad", ["controls", "parent", "receiver"])
def test_solo_never_means_weaken_controls_or_substitute_actor(pilot, bad):
    p = pilot
    r = solo_plan(p)
    if bad == "controls":
        r["plan"]["tasks"][0]["charter"]["require"] = []
    elif bad == "parent":
        r["plan"]["nodes"][1].pop("parent")
    else:
        r["assignments"]["step0"]["receiver"] = p.ids["judge"]
    assert not p.finish(p.book("PROPOSE"), r)["accepted"]
    assert not p.db.list("tasks")


def test_draft_preference_cannot_be_ignored_or_overwrite_live_work(pilot):
    p = pilot
    before = deepcopy(p.db.get("planning_cases", p.pid))
    saved = staffing_evidence.set_preference(p.db, p.pid, staffing_evidence.Preference(version=2, mode="specialists"))
    assert saved["authority"] == "NONE"
    with pytest.raises(HTTPException):
        engineering.begin(p.db, p.pid, p.ids["lead"], saved["version"], p.spec)
    assert p.db.get("planning_cases", p.pid)["authorization"] == before["authorization"]
    assert not p.db.list("tasks")


def test_history_is_opt_in_comparable_and_older_model_never_transferred(pilot):
    p = pilot
    src = engineering.register(p.db, key="older-model", goal="Unrelated legacy test")["project_id"]
    advice = staffing_evidence.recommendation(p.db, p.pid, profile(reference_projects=[src]))
    assert advice["cases"] == 0 and advice["references_without_comparable_results"] == 1
    assert advice["since"] is None
    assert "staffing" not in p.db.get("planning_cases", src)



def test_high_risk_review_demands_specific_authorized_evidence(pilot):
    from tests.addendum.test_reviewed_dispatch import prepare
    p = pilot
    p.spec["staffing"] = profile(risk="high").model_dump(mode="json")
    p.do("PROPOSE", prepare(p))
    assert not p.review_plan()["accepted"]
    assert not p.review_plan(risk_review={"failure_mode": "lost write", "recovery_check": "replay",
                                         "evidence": ["unknown"]})["accepted"]
    assert p.review_plan(risk_review={"failure_mode": "lost write", "recovery_check": "replay",
                                     "evidence": ["brief"]})["accepted"]
    assert not p.db.list("tasks")


def test_preview_through_workbench_is_read_only_then_profile_saved_for_new_plan(pilot, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane.local_workbench import install
    from services.control_plane.main import create_app
    p = pilot
    app = create_app()
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    install(app, dist, BUILD, p.instance)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    url = "/api/v1/workbench/projects/" + p.pid
    headers = {"Origin": "http://127.0.0.1:7100"}
    facts = profile().model_dump(mode="json")
    r = client.post(url + "/staffing-preview", json={"version": 2, "profile": facts}, headers=headers)
    assert r.status_code == 200 and r.json()["mode"] == "solo"
    assert client.get(url).json()["version"] == 2 and not p.db.list("tasks")
    r = client.put(url + "/staffing-preference", json={"version": 2, "profile": facts, "mode": "auto"}, headers=headers)
    assert r.status_code == 200 and r.json()["authority"] == "NONE"
    after = client.get(url).json()
    # One authoritative GET serves the read-only brief and the editable staffing preference.
    from datetime import datetime
    assert datetime.fromisoformat(after["snapshot_read_at"]).tzinfo is not None
    assert after["project_id"] == p.pid and after["can_suggest_staffing"] and not p.db.list("tasks")
    assert after["staffing_profile"] == facts and after["staffing"]["measured"]["actual_participants"] == 0
    p.spec.update(executors=[p.ids["worker"]], staffing=profile(model_version="NEW").model_dump(mode="json"))
    with pytest.raises(HTTPException):
        engineering.begin(p.db, p.pid, p.ids["lead"], after["version"], p.spec)
    p.spec["staffing"] = facts
    assert engineering.begin(p.db, p.pid, p.ids["lead"], after["version"], p.spec)["stage"] == "BASELINE"
    assert client.put(url + "/staffing-preference", json={"version": after["version"], "mode": "parallel"},
                      headers=headers).status_code == 409
    assert not p.db.list("tasks")


def test_cost_distinguishes_unmeasured_reservation_from_applied_native_work():
    state = {"bindings": {"t": {}}, "engineering": {"execution": [
        {"status": "RESERVED", "actor": "unstarted", "at": "2026-11-04T09:00:00+00:00"},
        {"status": "APPLIED", "key": "a", "channel": "source", "actor": "worker", "usage": {
         "status": "OBSERVED", "input_tokens": 35}, "at": "2026-11-04T09:00:00+00:00",
         "settled_at": "2026-11-04T09:00:03+00:00"}]}}
    assert staffing_evidence.cost(state) == {"orders": 1, "actual_participants": 1, "native_calls": 2,
        "measured_calls": 1, "input_tokens": 35, "timed_calls": 1, "summed_call_seconds": 3.0}


def test_three_mandatory_real_specialty_seats_cannot_be_substituted_by_one_actor(pilot):
    p = pilot
    p.spec["staffing"] = profile(specialties=["design", "ops", "qa"]).model_dump(mode="json")
    p.spec["roundtable"] = True
    p.spec["experts"] = [{"role": r, "actor": p.ids["design"], "sources": ["rule"]} for r in ("design", "ops", "qa")]
    with pytest.raises((HTTPException, ValidationError)):
        engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)
    assert not p.db.list("tasks")



@pytest.mark.parametrize(("other_read","other_write","dependency","ok"), [
    (["reference"], ["api"], ["manager"], True), (["SITE/a"], ["api"], ["manager"], False),
    ([], ["Site/nested"], ["manager"], False), ([], ["api"], ["web"], False)])
def test_parallel_frontier_requires_real_independent_workspaces(other_read, other_write, dependency, ok):
    from types import SimpleNamespace as Item
    state = {"spec": {"executors": ["manager", "w1", "w2"]}}
    tasks = {"manager": Item(dependencies=[], charter=Item(read=[], write=[])),
        "web": Item(dependencies=["manager"], charter=Item(read=["reference"], write=["site"])),
        "data": Item(dependencies=dependency, charter=Item(read=other_read, write=other_write))}
    owners = {k: {"receiver": v} for k, v in zip(tasks, state["spec"]["executors"], strict=True)}
    if ok:
        staffing.check_independent_frontier(state, tasks, owners)
    else:
        with pytest.raises(HTTPException):
            staffing.check_independent_frontier(state, tasks, owners)


def test_owner_required_three_specialties_cannot_be_skipped_or_reduced(pilot):
    p = pilot
    p.ids["qa"] = p.lab.cap("qa")["capability_id"]
    p.spec["staffing"] = profile(specialties=["design", "ops", "qa"]).model_dump(mode="json")
    p.spec.update(roundtable=True, experts=[{"role": name, "actor": p.ids[name], "sources": ["rule", "test"]}
                                           for name in ("design", "ops", "qa")])
    assert engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)["stage"] == "BASELINE"
    p.do("BASELINE", p.base)
    assert not p.finish(p.book("TRIAGE"), p.triage())["accepted"]
    assert not p.finish(p.book("TRIAGE"), p.triage("GAP", ("design", "ops")))["accepted"]
    p.do("TRIAGE", p.triage("GAP", ("design", "ops", "qa")))
    assert not p.db.list("tasks")


def test_single_executor_is_still_labeled_as_worker(pilot):
    from services.control_plane import workbench_roles
    p = pilot
    solo_plan(p)
    people = workbench_roles.roster(p.db.get("planning_cases", p.pid))
    assert people[p.ids["worker"]] == "执行者 1"
    assert people[p.ids["judge"]] == "独立复核"
    assert "负责人" not in people.values()



def test_native_control_report_covers_only_the_selected_solo_worker(pilot):
    from services.control_plane import host, native_controls, planning
    from tests.addendum.test_desktop_controls import installed
    p = pilot
    team = installed(p)
    state = p.db.get("planning_cases", p.pid)
    worker = p.ids["worker"]
    state["spec"].update(executors=[worker], staffing=profile().model_dump(mode="json"))
    person = planning.participant(p.db, worker)
    task = host.TaskProposal.model_validate({"key": "sole", "node": "worker", "title": "test", "description": "test",
        "charter": {"tools": ["text", "files"], "harness": "codex", "network": "deny", "write": ["site"],
                    "require": ["native_files", "native_tools", "native_network"]}})
    report = native_controls.report(state, worker, person, [task], team)
    assert set(report["verified"]) == set(governance.NATIVE[:3])
    with pytest.raises(HTTPException):
        native_controls.report(state, p.ids["judge"], planning.participant(p.db, p.ids["judge"]), [task], team)
    team.client.controls[person["identity"]["provider_session_id"]]["readback"]["cwd_verified"] = False
    with pytest.raises(HTTPException):
        native_controls.report(state, worker, person, [task], team)


def test_distinct_experts_cannot_inflate_one_specialty(pilot):
    p = pilot
    p.spec["staffing"] = profile(specialties=["design"]).model_dump(mode="json")
    p.spec.update(roundtable=True, experts=[{"role": "design", "actor": p.ids[name], "sources": ["rule"]}
                                           for name in ("design", "ops")])
    with pytest.raises(HTTPException, match="specialty"):
        engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)
    assert not p.db.list("tasks")


def signed_solo(p, monkeypatch, managed=True, prior_proof=False, two_orders=False):
    # Real planning/approval and native transport validation. Only OS consent and model replies are fakes.
    from tests.addendum import test_desktop_controls as desktop
    def reviewed(case, _proofs):
        plan = solo_plan(case, managed_solo=managed, share_aggregate=True)
        if two_orders:
            second = deepcopy(plan["plan"]["tasks"][0])
            second.update(key="second", title="Work on another directory")
            second["charter"]["write"] = ["other"]
            plan["plan"]["tasks"].append(second)
            plan["assignments"]["second"] = deepcopy(plan["assignments"]["step0"])
        case.do("PROPOSE", plan)
        assert case.review_plan()["accepted"]
    monkeypatch.setattr(desktop, "reviewed", reviewed)
    team = desktop.installed(p)
    if prior_proof:
        governance.attest(p.db, p.ids["worker"], {k: fingerprint(k) for k in governance.NATIVE[:3]},
                          now() + timedelta(hours=1), BUILD)
    verified(monkeypatch, lambda *a: None)
    shown = desktop.preview(p, team)
    assert ("managed_solo" in shown) == managed and not shown["blocked"]
    receipt = desktop.sign(p, team, shown)
    assert ("managed_solo" in receipt) == managed
    return team


@pytest.mark.parametrize("mode", ["managed", "managed_recovery", "prior_proof", "manual", "owner_request", "not_opted_in"])
def test_opt_in_real_native_dispatch_history_distinguishes_unattended_and_owner(pilot, monkeypatch, tmp_path, mode):
    from threading import Lock
    from services.control_plane import native_run, workbench_roles
    from services.control_plane.codex_session import Reply
    from services.control_plane.native_planning import command
    from services.control_plane.planning.contracts import ImportedUsage
    from tests.addendum.test_native_execution import submit
    p = pilot
    team = signed_solo(p, monkeypatch, managed=mode != "not_opted_in", prior_proof=mode == "prior_proof")
    board = lambda: command(team, {"op": "board"})
    state = lambda: p.db.get("planning_cases", p.pid)
    team.guard, team.closed = Lock(), False
    team.driver = native_run.Driver(team)
    if mode == "not_opted_in":
        assert "dispatch_ticket" not in board()
        with pytest.raises(HTTPException):
            command(team, {"op": "run", "ticket": state()["engineering"]["receipt"]["digest"] + ":" + str(state()["version"])})
        assert not state()["engineering"].get("execution")
        return
    tid, = state()["bindings"]
    if mode == "owner_request":
        ask = workbench_roles.Message(action="request_claim", task_id=tid, key="request")
        assert workbench_roles.message(p.db, p.pid, "OWNER", ask) == workbench_roles.message(p.db, p.pid, "OWNER", ask)
    replies = [{"action": "claim", "start": True}, {"action": "files", "write": [
        {"path": "site/index.html", "content": "<p>review test</p>"}]}, submit("real handler output"),
        {"action": "review", "conclusion": "PASSED", "reason": "checked original"}]
    def transport(sid, packet):
        idx = 4 - len(replies)
        who = "worker" if idx < 3 else "judge"
        assert sid == p.db.get("host_capabilities", p.ids[who])["declaration"]["identity"]["provider_session_id"]
        ref = "staffing-turn-" + str(idx)
        return Reply(ref, replies.pop(0), ImportedUsage(status="OBSERVED", input_tokens=3, output_tokens=2,
            ref="codex:" + ref, source_ref=f"codex:{sid}:{ref}"))
    team.client.turn = transport
    # Real private transports can have batch capability. Solo must never even select a wave.
    from services.control_plane import native_parallel
    def no_batch(*_args, **_kwargs):
        pytest.fail("a single-executor approval does not authorize a concurrent wave")
    team.client.turn_many = no_batch
    monkeypatch.setattr(native_parallel, "select", no_batch)
    if mode != "manual":
        assert command(team, {"op": "run", "ticket": board()["dispatch_ticket"]})["status"] == "RUNNING"
    for turn_no in range(4):
        if mode == "managed_recovery" and turn_no == 2:
            import sqlite3
            from services.control_plane import native_execution
            def locked_settle(_db, _pid, _ticket, details):
                assert details["action"] == "submit"
                raise sqlite3.OperationalError("simulated lost settlement")
            with monkeypatch.context() as patch:
                patch.setattr(native_execution, "_finish", locked_settle)
                team.driver.tick()
            team.driver.tick()
            assert team.driver.status == "RECONCILE" and len(replies) == 1
            request = {"op":"reconcile_request","ticket":state()["engineering"]["execution"][-1]["key"]}
            assert command(team, request)["status"] == "RECONCILED"
            assert command(team, request)["status"] == "ALREADY_RECORDED" and len(replies) == 1
        elif mode == "manual":
            assert command(team, {"op": "next_ready", "ticket": board()["dispatch_ticket"]})["status"] == "APPLIED"
        else:
            team.driver.tick()
            assert team.driver.status == "RUNNING"
    assert not replies and board()["project_status"] == "COMPLETED"
    assert (tmp_path / "workspaces" / p.pid / "site/index.html").is_file()
    stats = staffing_evidence.telemetry(p.db, state())
    result, = stats["observations"]
    assert result["first_pass"] and not result["defects"] and not result["rework"]
    assert result["unattended"] == (mode in ("managed", "managed_recovery", "prior_proof"))
    assert result["interrupted"] == (mode == "managed_recovery")
    assert stats["interventions"] == int(mode == "owner_request")
    out = staffing_evidence.recommendation(p.db, "another-project", profile(reference_projects=[p.pid]))
    assert out["cases"] == 1 and out["first_pass"] == 1 and out["unattended"] == int(mode in ("managed", "managed_recovery", "prior_proof"))
    assert out["interventions"] == stats["interventions"]


def test_missing_or_changed_solo_approval_cannot_enable_run(pilot, monkeypatch):
    from services.control_plane import native_dispatch
    p = pilot
    signed_solo(p, monkeypatch)
    state = p.db.get("planning_cases", p.pid)
    for change in ("receipt", "digest", "scope", "reviewer", "plan", "opt_out"):
        copy = deepcopy(state)
        work = copy["engineering"]
        if change == "receipt":
            del work["receipt"]["managed_solo"]
        elif change == "digest":
            work["receipt"]["digest"] = "0" * 64
        elif change == "scope":
            work["scope"] += " updated"
        elif change == "reviewer":
            copy["spec"]["reviewer"] = copy["spec"]["executors"][0]
        elif change == "plan":
            copy["proposal"] = "0" * 64
        else:
            copy["spec"]["staffing"]["managed_solo"] = False
        with pytest.raises(HTTPException):
            native_dispatch.active(p.db, copy)
            native_dispatch.verify_approval(p.db, copy)
    assert not p.db.list("attempts")


def test_owner_return_and_project_wide_question_count_once_each(pilot, monkeypatch):
    from services.control_plane import workbench_roles
    from tests.addendum.test_native_execution import active, take, submit
    p = active(pilot, monkeypatch)
    ask = workbench_roles.Message(action="ask", key="owner-ask", target=p.ids["developer"], text="Status?")
    m = workbench_roles.message(p.db, p.pid, "OWNER", ask)
    assert take(p, "developer", dict(action="answer", text="Checking"))["status"] == "APPLIED"
    workbench_roles.message(p.db, p.pid, "OWNER", workbench_roles.Message(action="close", message_id=m["id"]))
    take(p, "developer", {"action": "claim", "start": True})
    take(p, "developer", submit("check"))
    aid = p.db.get("tasks", p.first)["attempt_ids"][-1]
    request = workbench_roles.Message(action="return_order", task_id=p.first, attempt_id=aid, key="redo", text="Fix scope")
    first = workbench_roles.message(p.db, p.pid, "OWNER", request)
    assert first == workbench_roles.message(p.db, p.pid, "OWNER", request)
    ids = staffing_evidence.owner_interventions(p.db, p.db.get("planning_cases", p.pid))
    assert ids == {m["id"]: None, first["id"]: p.first}


def test_solo_two_signed_orders_expired_first_does_not_starve_second(pilot, monkeypatch):
    from datetime import datetime
    from services.control_plane import workbench_roles
    from services.control_plane.native_planning import command
    from tests.addendum.test_native_execution import take
    p = pilot
    p.team = signed_solo(p, monkeypatch, two_orders=True)
    p.called = []
    board = lambda: command(p.team, {"op": "board"})
    key = lambda: board()["dispatch_ticket"]
    a, b = [r["task_id"] for r in board()["orders"]]
    first = take(p, "worker", {"action": "claim", "start": True}, ticket=key(), op="next_ready")
    assert first["status"] == "APPLIED"
    aid, = p.db.get("tasks", a)["attempt_ids"]
    limit = datetime.fromisoformat(p.db.get("attempts", aid)["lease_expires_at"])
    # Freeze only the clock used to render the scheduler's board; never synthesize approval or a lease.
    monkeypatch.setattr(workbench_roles, "now", lambda: limit + timedelta(seconds=1))
    assert [o["phase"] for o in board()["orders"]] == ["EXPIRED", "DISPATCHED"]
    question = workbench_roles.Message(action="ask", key="expired-only", task_id=a,
                                       target="OWNER", text="Only affects expired A")
    workbench_roles.message(p.db, p.pid, p.ids["worker"], question)
    second = take(p, "worker", {"action": "claim", "start": True}, ticket=key(), op="next_ready")
    assert second["status"] == "APPLIED"
    assert p.db.get("tasks", a)["attempt_ids"] == [aid] and len(p.db.get("tasks", b)["attempt_ids"]) == 1
    entries = p.db.get("planning_cases", p.pid)["engineering"]["execution"]
    assert [entry["task"] for entry in entries] == [a,b] and all(entry["actor"] == p.ids["worker"] for entry in entries)
    # Work on B must still stop for a project-wide owner decision.
    workbench_roles.message(p.db, p.pid, p.ids["worker"], workbench_roles.Message(
        action="ask", key="global", target="OWNER", text="Project scope"))
    waiting = command(p.team, {"op": "next_ready", "ticket": key()})
    assert waiting["waiting"] == [{"task":None,"reason":"OWNER"}] and len(p.called) == 2


@pytest.mark.parametrize("blocked", ["held", "dependent", "expired"])
def test_solo_scheduler_respects_order_priority_and_question_scope(blocked):
    from services.control_plane.native_dispatch import choices
    state = dict(spec={"lead":"root","executors":["w"],"reviewer":"review"},
                 engineering={"messages":{"q":dict(task_id="A",sender="w",target="OWNER",status="RECORDED")}})
    a = dict(task_id="A", phase="EXPIRED" if blocked=="expired" else "DISPATCHED", hold=blocked=="held",
             waiting_for=["parent"] if blocked=="dependent" else [], questions=1, receiver="w")
    b = dict(task_id="B", phase="DISPATCHED", hold=None, waiting_for=[], questions=0, receiver="w")
    c = dict(b, task_id="C", phase="SUBMITTED")
    assert list(choices(state,[a,b,c])) == [("review",c,None),("w",b,None)]
    own = dict(task_id="B", sender="w", target="root", status="RECORDED")
    state["engineering"]["messages"]["b"] = own
    assert next(choices(state,[a,dict(b,questions=1),c])) == ("root",None,own)
    project = dict(own,task_id=None)
    state["engineering"]["messages"]["project"] = project
    assert list(choices(state,[a,b,c])) == [("root",None,project)]


def test_approved_solo_recovers_only_original_submit_metering_then_requires_independent_review(pilot, monkeypatch):
    import sqlite3
    from services.control_plane import native_execution, native_turn_recovery
    from services.control_plane.native_planning import command
    from tests.addendum.test_native_execution import take, submit
    p = pilot
    p.team = signed_solo(p, monkeypatch)
    p.called = []
    state = lambda: p.db.get("planning_cases", p.pid)
    def step(who, answer):
        key = command(p.team, {"op": "board"})["dispatch_ticket"]
        return take(p, who, answer, ticket=key, op="next_ready")
    step("worker", {"action": "claim", "start": True})
    step("worker", {"action": "files", "write":[{"path":"site/index.html","content":"signed original"}]})
    def interrupted(_db, _pid, _ticket, details):
        assert details["action"] == "submit"
        raise sqlite3.OperationalError("simulated lost settlement after original submission")
    with monkeypatch.context() as patch:
        patch.setattr(native_execution, "_finish", interrupted)
        with pytest.raises(sqlite3.OperationalError):
            step("worker", submit("approved project output"))
    s = state()
    last = s["engineering"]["execution"][-1]
    assert last["status"] == "RESERVED"
    report = native_turn_recovery.inspect_request(p.db, p.pid, s["authorization"], last["key"])
    assert (report["model"],report["settlement"],report["delivery"]) == ("RETURNED","RESERVED","ORIGINAL_FILES_PRESENT")
    req = {"op":"reconcile_request","ticket":last["key"]}
    # A forged solo grant cannot turn the same terminal into permission to settle.
    forged = deepcopy(s)
    forged["engineering"]["receipt"]["managed_solo"] = "0" * 64
    p.db.put("planning_cases", forged, expected_version=s["version"])
    with pytest.raises(HTTPException):
        command(p.team, req)
    assert state()["engineering"]["execution"][-1] == last and len(p.called) == 3
    original = state()
    original["engineering"]["receipt"] = s["engineering"]["receipt"]
    p.db.put("planning_cases", original, expected_version=original["version"])
    assert command(p.team, req)["status"] == "RECONCILED"
    assert command(p.team, req)["status"] == "ALREADY_RECORDED"
    restored = state()["engineering"]["execution"]
    assert len(restored) == len(p.called) == 3 and restored[-1]["charged"] == 21
    assert len(p.db.list("host_results")) == 1 and not p.db.get("attempts", last["attempt"])["review_id"]
    assert step("judge", {"action":"review","conclusion":"PASSED","reason":"independent original"})["phase"] == "DONE"
    stats = staffing_evidence.telemetry(p.db, state())
    obs, = stats["observations"]
    assert obs["interrupted"] and not obs["unattended"] and stats["input_tokens"] == 80
    assert stats["measured_calls"] == stats["native_calls"] == 4


def test_approved_solo_unknown_does_not_replay_or_charge_even_with_idle_second_order(pilot, monkeypatch):
    from services.control_plane import native_turn_recovery
    from services.control_plane.native_planning import command
    from tests.addendum.test_native_execution import take
    p = pilot
    p.team = signed_solo(p, monkeypatch, two_orders=True)
    p.called = []
    key = command(p.team, {"op":"board"})["dispatch_ticket"]
    def disconnect(_packet):
        raise TimeoutError("synthetic lost private turn")
    with pytest.raises(TimeoutError):
        take(p, "worker", {"action":"claim","start":True}, ticket=key, op="next_ready", during=disconnect)
    state = p.db.get("planning_cases",p.pid)
    entry, = state["engineering"]["execution"]
    read = lambda: native_turn_recovery.inspect_request(p.db,p.pid,state["authorization"],entry["key"])
    for _ in range(2):
        assert command(p.team, {"op":"reconcile_request","ticket":entry["key"]})["status"] == "UNRESOLVED"
        assert read()["model"] == "UNKNOWN" and not read()["usage"] and read()["settlement"] == "RESERVED"
        key = command(p.team, {"op":"board"})["dispatch_ticket"]
        with pytest.raises(HTTPException):
            command(p.team, {"op":"next_ready","ticket":key})
    assert len(p.called) == 1 and not p.db.list("attempts") and not p.db.list("native_turn_terminals")
    assert p.db.get("planning_cases", p.pid)["engineering"]["execution"] == [entry]
