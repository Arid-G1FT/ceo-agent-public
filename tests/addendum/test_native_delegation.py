"""Synthetic isolated transport exercises original orders, private planning, split receipts and review."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.control_plane import planning, system_ops, workbench_roles
from services.control_plane.native_planning import command
from services.control_plane.workbench_owner import verify_owner
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_delegation import split
from tests.addendum.test_desktop_controls import preview, sign
from tests.addendum.test_engineering_iteration import finished, request
from tests.addendum.test_native_execution import active, board, state, submit, take
from tests.addendum.test_reviewed_dispatch import pilot, verified


@pytest.fixture
def ready(pilot, monkeypatch):
    pilot.spec["execution_budget"] = {"requests": 200, "tokens": 200000}
    return active(pilot, monkeypatch)


def proposal(p, designs):
    branches = state(p)["engineering"]["iteration"]["branches"]
    nodes = [dict(key="root", profile="router", title="coordinate", mission="accept integration",
                  reason="project", permissions=["text", "files"], budget=dict(requests=60, tokens=60000))]
    tasks, assignments = [], {}
    for b in branches:
        key = b["key"]
        directions = [i for i, d in designs.items() if d["actor"] == b["manager"]]
        nodes.append(dict(key=key, parent="root", profile="project_manager", title=key, mission=b["brief"],
                          reason="specialty", permissions=["text", "files"], budget=dict(requests=40, tokens=40000)))
        tasks.append(dict(key=key, node=key, title=key, description="organize "+key,
                          charter=dict(tools=["text"], harness="codex")))
        assignments[key] = dict(receiver=b["manager"], handoff="deliver "+key, directions=directions, continuing=True)
    return dict(plan=dict(nodes=nodes, tasks=tasks), assignments=assignments,
                decisions={k: "keep the revised design" for k in designs}, evidence=["brief"],
                expected_gain="team ownership", experiment="exercise every seat", risks=["integration"], ask="local work")


def decide(p, *, before_proposal=None, after_review=None):
    from tests.v2_kernel.test_design_roundtable import draft, challenge

    def step():
        return command(p.team, {"op": "next"})

    def root(work, answer):
        return command(p.team, dict(op="reply", ticket=work["ticket"], answer=answer))

    def turn(thread, work):
        ctx = work["context"]
        if work["kind"] == "REVIEW_PLAN":
            assert len(ctx["designs"]) == 3
            if observed:
                assert ctx["pending_tests"][0]["summary"] == observed
            answer = dict(proposal=ctx["proposal"], verdict="ACCEPT", originals_verified=True, boundary_verified=True,
                          budget_verified=True, evidence=["brief"], reason="verified")
        elif work["kind"] == "FIRST":
            answer = draft("design")
            answer["design"]["solution"] += ctx["role"]
            answer["evidence"] = [ctx["source"]]
        elif ctx["design_phase"] == "CHALLENGE":
            answer = challenge(work)
        else:
            answer = dict(question=ctx["question_id"], response="已处理冲突", design=dict(ctx["previous"],
                          risk="同名旧版本重复", mitigation="保留单调版本并检测重发"), evidence=[ctx["source"]])
        return SimpleNamespace(usage=ImportedUsage(ref=work["ticket"]), answer=answer)

    command(p.team, request())
    p.team.client.turn = turn
    assert root(step(), p.base)["accepted"]
    seats = state(p)["engineering"]["iteration"]["branches"]
    triage = p.triage("GAP", invites=[dict(actor=b["manager"], source=b["key"], need=b["brief"]) for b in seats])
    assert root(step(), triage)["accepted"]
    for i in range(9):
        assert step()["accepted"], i
    assess = step()
    designs = assess["context"]["designs"]
    assert root(assess, dict(decisions={k: dict(action="ADOPT", reason="fits the brief") for k in designs},
                             evidence=["brief"]))["accepted"]
    observed = before_proposal() if before_proposal else None
    plan = proposal(p, designs)
    assert root(step(), plan)["accepted"]
    assert step()["stage"] == "AWAITING_APPROVAL"
    if after_review:
        observed = after_review()
        assert root(step(), plan)["accepted"]
        assert step()["stage"] == "AWAITING_APPROVAL"


def test_new_test_observation_stays_unverified_until_one_combined_hello(finished, monkeypatch):
    from services.control_plane import windows_consent, workbench_owner
    from services.control_plane.planning import panel
    from tests.v2_kernel import test_design_roundtable as samples

    p = finished
    challenge = samples.challenge
    seen = []

    def conflict(work):
        answer = challenge(work)
        if not seen:
            answer.update(blocking=True, issue="TEST", reopen="核对双窗口的冲突证据")
        seen.append(True)
        return answer

    monkeypatch.setattr(samples, "challenge", conflict)
    # The completed-round fixture stubbed verify_owner. Exercise the real presentation up to the OS boundary.
    verified(monkeypatch, verify_owner)
    prompts = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: prompts.append(args))
    summary = "在两个真实窗口按顺序提交，旧版收到冲突状态；仅协议实验，成品另验。"

    replacement = summary + " 重放未增加答题次数。"

    def observe():
        before = state(p)
        [objection] = panel.unresolved(before)
        req = {"op": "observe", "answer": dict(objection=objection, evidence=["brief"], summary=summary)}
        assert not planning.view(p.db, p.pid)["next"]
        assert command(p.team, {"op": "next"})["test_observation"]
        with pytest.raises(HTTPException):
            panel.stage_test(p.db, p.pid, req["answer"])
        for bad in ({"objection": "unknown"}, {"summary": ""}, {"evidence": ["not-offered"]}):
            with pytest.raises((HTTPException, ValueError)):
                command(p.team, {**req, "answer": {**req["answer"], **bad}})
        assert state(p) == before
        record = command(p.team, req)
        assert record["status"] == "PENDING_OWNER" and record == command(p.team, req)
        assert panel.unresolved(state(p)) == [objection] and not state(p)["bindings"]
        changed = dict(req["answer"], summary=replacement)
        with pytest.raises(HTTPException):
            command(p.team, {"op": "observe", "answer": changed})
        changed["supersedes"] = record["version"]
        update = {"op": "observe", "answer": changed}
        new = command(p.team, update)
        assert new["version"] != record["version"] and command(p.team, update) == new
        assert any(h.get("superseded_test", {}).get("version") == record["version"] for h in state(p)["history"])
        with pytest.raises(HTTPException):
            command(p.team, req)
        for kind in ("FACT", "CEO"):
            other = state(p)
            other["blockers"][0]["issue"] = kind
            assert panel.unresolved(other, for_review=True) == [objection]
        assert not panel.observations(state(p)) and not prompts
        assert planning.view(p.db, p.pid)["next"]["kind"] == "PROPOSE"
        back = {"op": "observe", "answer": dict(req["answer"], supersedes=new["version"])}
        latest = command(p.team, back)
        assert latest != record and latest == command(p.team, back)
        with pytest.raises(HTTPException):
            command(p.team, update)
        return summary

    def revise():
        first = preview(p, p.team)
        back = workbench_owner.Action(action="return", reason="补全重试后记录。", digest=first["digest"])
        assert workbench_owner.decide(p.db, p.pid, p.team.build, p.instance, back, native=p.team)["stage"] == "PROPOSE"
        assert len(prompts) == 1 and "退回提案" in prompts.pop()[2]
        assert not state(p)["bindings"] and not panel.observations(state(p))
        [pending] = first["pending_tests"]
        command(p.team, {"op": "observe", "answer": dict(objection=pending["objection"], evidence=["brief"],
                                                        summary=replacement, supersedes=pending["version"])})
        return replacement

    decide(p, before_proposal=observe, after_review=revise)
    shown = preview(p, p.team)
    assert not prompts and not state(p)["bindings"] and panel.unresolved(state(p))
    assert shown["pending_tests"][0]["summary"] == replacement
    digest = shown["test_digest"]

    def action(proof):
        body = workbench_owner.Action(action="approve", digest=shown["digest"], test_digest=proof)
        return workbench_owner.decide(p.db, p.pid, p.team.build, p.instance, body, native=p.team)

    for bad in (None, "f"*64):
        with pytest.raises(HTTPException):
            action(bad)
    assert not prompts

    def cancel(*args):
        raise HTTPException(422, "cancel")

    monkeypatch.setattr(windows_consent, "_confirm", cancel)
    with pytest.raises(HTTPException):
        action(digest)
    assert not state(p)["bindings"] and panel.unresolved(state(p)) and not panel.observations(state(p))
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: prompts.append(args))
    receipt = action(digest)
    assert receipt["test_digest"] == digest and action(digest) == receipt
    [(_, _, title, detail)] = prompts
    assert "核实实验记录并确认实施派单" in title and shown["digest"][:12] in title
    assert digest[:12] in detail and replacement in detail and "核对双窗口的冲突证据" in detail
    assert len(board(p)["orders"]) == 3 and not panel.unresolved(state(p))
    assert panel.observations(state(p))[0]["summary"] == replacement
    from services.control_plane import native_reconnect
    _, assignments = native_reconnect._approved(p.db, state(p))
    assert assignments == shown["assignments"]
    tampered = state(p)
    tampered["blockers"][0]["pending_test"]["summary"] += "changed"
    assert panel.unresolved(tampered) and not panel.observations(tampered)
    with pytest.raises(HTTPException):
        action(None)
    altered = state(p)
    altered["engineering"]["receipt"]["test_digest"] = "0"*64
    assert panel.unresolved(altered) and not panel.observations(altered)
    assert take(p, "seat-0", dict(action="claim", start=True))["phase"] == "RUNNING"
    info = workbench_owner.implementation(p.db, state(p), p.team.build, p.instance)
    stop = workbench_owner.Revocation(digest=info["revoke_digest"], reason="Stop local work")
    workbench_owner.revoke(p.db, p.pid, p.team.build, p.instance, stop, None)
    assert panel.unresolved(state(p)) and not panel.observations(state(p))
    with pytest.raises(HTTPException):
        action(digest)


def approved(p, monkeypatch):
    decide(p)
    confirmations = []
    verified(monkeypatch, lambda *args: confirmations.append(True))
    shown = preview(p, p.team)
    assert not shown["blocked"] and len(shown["control_reports"]) == 9
    assert len(shown["iteration"]["branches"]) == 3 and not state(p)["bindings"]
    receipt = sign(p, p.team, shown)
    assert receipt == sign(p, p.team, shown) and confirmations == [True]
    assert len(board(p)["orders"]) == 3


def review(p, passed=True):
    return take(p, "seat-12", {"action":"review", "conclusion":"PASSED" if passed else "CHANGES_REQUESTED",
                                "reason":"scope verified" if passed else "revise the division"})


def test_native_manager_cannot_delegate_without_independent_review(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    claim = dict(action="claim", start=True)
    assert take(p, "seat-0", claim)["phase"] == "RUNNING"
    assert take(p, "seat-0", submit("no split"))["status"] == "REJECTED"
    authored = dict(action="submit", summary="specialty plan", split=split())
    assert take(p, "seat-0", authored)["phase"] == "SUBMITTED"
    assert len(board(p)["orders"]) == 3
    assert review(p, False)["phase"] == "RETURNED"
    assert len(board(p)["orders"]) == 3
    assert take(p, "seat-0", claim)["phase"] == "RUNNING"
    assert take(p, "seat-0", authored)["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"
    result = board(p)["orders"]
    assert {item["receiver"] for item in result if item.get("kind") == "worker"} == {p.ids["seat-4"], p.ids["seat-3"]}
    assert p.ids["seat-5"] not in [item["receiver"] for item in result]
    assert len(workbench_roles.board(p.db, p.pid, p.ids["seat-1"])["orders"]) == 1
    assert len(workbench_roles.board(p.db, p.pid, p.ids["seat-0"])["orders"]) == 4
    with pytest.raises(HTTPException):
        workbench_roles.message(p.db, p.pid, p.ids["seat-1"], workbench_roles.Message(
            action="ask", target=p.ids["lead"], task_id=result[3]["task_id"], text="other branch", key="ask"))
    with p.db.connect() as conn:
        system_ops.verify_references(system_ops.snapshot_records(conn))


def ask(p, who, role, answerer):
    sent = take(p, who, dict(action="ask", target=role, text="Confirm the integration contract"))
    assert sent["status"] == "APPLIED"
    if answerer == "lead":
        mid = sent["result"]["question"]
        task_id = state(p)["engineering"]["messages"][mid]["task_id"]
        for action in ("ack", "answer"):
            data = dict(action=action, message_id=mid, task_id=task_id)
            if action == "answer":
                data["text"] = "Test fixture compared the current files"
            command(p.team, dict(op="message", answer=data))
    else:
        assert take(p, answerer, dict(action="answer", text="Use v2"))["status"] == "APPLIED"
    assert take(p, who, dict(action="close"))["status"] == "APPLIED"


def test_three_independent_splits_six_workers_and_join(finished, monkeypatch, tmp_path):
    p = finished
    approved(p, monkeypatch)
    claim = dict(action="claim", start=True)
    for i in range(3):
        lead = f"seat-{i}"
        assert take(p, lead, claim)["phase"] == "RUNNING"
        if i == 0:
            ask(p, lead, "Web负责人", "seat-1")
        assert take(p, lead, dict(action="submit", summary=lead, split=split()))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert len(board(p)["orders"]) == 13
    workers = set()
    for i, key in enumerate(("cards", "web", "storage")):
        for slot, file in ((2, "lessons/a.js"), (1, "index.js")):
            who = f"seat-{2 + 3*i + slot}"
            workers.add(who)
            assert take(p, who, claim)["phase"] == "RUNNING"
            path = "rounds/second/" + key + "/" + file
            if key == "cards" and slot == 2:
                stray = tmp_path / "workspaces" / p.pid / "rounds/second/stray.txt"
                stray.parent.mkdir(parents=True, exist_ok=True)
                stray.write_text("unexpected")
                assert take(p, who, dict(action="files", read=[dict(path="rounds/second/stray.txt")]))["status"] == "REJECTED"
                own = tmp_path / "workspaces" / p.pid / path
                own.parent.mkdir(parents=True, exist_ok=True)
                own.write_text("other writer")
                assert take(p, who, dict(action="files", write=[dict(path=path, content="replace")]))["status"] == "REJECTED"
                assert own.read_text() == "other writer"
                own.unlink()
                for attack in ("rounds/second/web/index.js", "site/index.html", path+"/extra.txt"):
                    assert take(p, who, dict(action="files", write=[dict(path=attack, content="bad")]))["status"] == "REJECTED"
            assert take(p, who, dict(action="files", write=[dict(path=path, content=who)]))["status"] == "APPLIED"
            assert take(p, who, submit(who))["phase"] == "SUBMITTED"
            assert review(p)["phase"] == "DONE"
            assert (tmp_path / "workspaces" / p.pid / path).read_text() == who
        lead = f"seat-{i}"
        assert take(p, lead, claim)["phase"] == "RUNNING"
        assert take(p, lead, submit("professional acceptance"))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert board(p)["project_status"] == "ACTIVE" and len(workers) == 6
    assert take(p, "seat-0", claim)["phase"] == "RUNNING"
    assert take(p, "seat-0", submit("no checks"))["status"] == "REJECTED"
    ask(p, "seat-0", "根协调者", "lead")
    item = tmp_path / "workspaces" / p.pid / "rounds/second/cards/lessons/a.js"
    original = item.read_bytes()
    item.write_text("unexpected change")
    assert take(p, "seat-0", submit("changed file"))["status"] == "REJECTED"
    item.write_bytes(original)
    assert take(p, "seat-0", submit("checked integration"))["phase"] == "SUBMITTED"
    item.write_text("late change")
    assert review(p)["status"] == "REJECTED"
    assert board(p)["project_status"] == "ACTIVE"
    item.write_bytes(original)
    assert review(p)["phase"] == "DONE"
    assert "kernel-deliveries.json" in str(p.called[-1]["record"])
    assert board(p)["project_status"] == "COMPLETED"
    assert len(p.db.list("tasks")) == 15 and all(t["status"] == "DONE" for t in p.db.list("tasks"))
    assert (tmp_path / "workspaces" / p.pid / "site/index.html").read_text() == "<p>First</p>"
    with p.db.connect() as conn:
        system_ops.verify_references(system_ops.snapshot_records(conn))


def test_round_view_projects_design_without_unlocking_messages(finished, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane.local_workbench import install
    from services.control_plane.main import create_app
    from services.control_plane.native_team import Controller

    p = finished
    decide(p)
    native = Controller(p.team.desktop, p.pid, p.team.build, p.instance, p.team.root)
    native.actors, native.client, native.launch_ref = p.team.actors, p.team.client, p.team.launch_ref
    native.client.live = lambda: True
    app = create_app()
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    install(app, dist, p.team.build, p.instance, native=native)
    page = TestClient(app, base_url="http://127.0.0.1:7100")
    view = page.get("/api/v1/workbench/projects/" + p.pid).json()
    assert view["native"]["status"] == "CONNECTED" and not view["unlocked"]
    assert not view["native"].get("verified_at") and not view.get("receipt")
    assert not view["board"]["orders"] and len(view["iteration"]["designs"]) == 3
    for rid, adopted in view["iteration"]["designs"].items():
        source = adopted["draft"]["id"]
        assert source == state(p)["cards"][rid]["draft"]
        assert adopted["draft"]["design"] == planning.original(p.db, state(p), source)["design"]
        assert adopted["draft"]["design"] != adopted["design"]
        assert adopted["question_id"] == state(p)["panel"]["questions"][adopted["actor"]]
    assert view["iteration"]["plan_reviews"][-1]["verdict"] == "ACCEPT"
    assert view["iteration"]["plan_reviews"][-1]["reason"] == "verified"
    assert view["iteration"]["history"][0]["orders"] == 2
    assert view["iteration"]["sources"].keys() == {"site/index.html"}
    assert "original" not in view["iteration"]["history"][0]
    assert "lease_id" not in str(view)


def test_supervised_restart_accepts_only_settled_matching_round(finished, monkeypatch):
    from services.control_plane import native_checkpoint as cp

    p = finished
    approved(p, monkeypatch)
    task = board(p)["orders"][0]["task_id"]
    assert take(p, "seat-0", dict(action="claim", start=True))["phase"] == "RUNNING"
    with pytest.raises(HTTPException, match="quiescent"):
        cp.capture(p.db, p.team)
    assert take(p, "seat-0", dict(action="submit", summary="new split", split=split()))["phase"] == "SUBMITTED"
    with pytest.raises(HTTPException, match="quiescent"):
        cp.capture(p.db, p.team)
    assert review(p)["phase"] == "DONE"
    before = board(p)["orders"]
    snap = cp.capture(p.db, p.team)
    assert "lease" not in str(snap) and "usage" not in str(snap) and "secret" not in str(snap)
    restored = SimpleNamespace(**vars(p.team))
    restored.actors, restored.client, restored.launch_ref = [], None, "new"
    cp.restore(p.db, restored, p.team.client, snap)
    assert restored.actors == p.team.actors and restored.launch_ref == p.team.launch_ref
    assert command(restored, {"op": "board"})["orders"] == before
    assert next(t for t in before if t["task_id"] == task)["phase"] == "DONE"
    for change in ({"stamp": "changed"}, {"launch_ref": "old"}, {"actors": list(reversed(snap["actors"]))}):
        with pytest.raises(HTTPException):
            cp.restore(p.db, restored, p.team.client, {**snap, **change})
        assert restored.client is None
    p.db.update("tasks", task, {"title": "unapproved"})
    with pytest.raises(HTTPException):
        cp.restore(p.db, restored, p.team.client, snap)


def test_other_manager_can_work_while_waiting_for_owner_without_taking_over(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    claim = dict(action="claim", start=True)
    left, right, last = [o["task_id"] for o in board(p)["orders"]]
    assert take(p, "seat-0", claim)["phase"] == "RUNNING"
    assert take(p, "seat-0", dict(action="ask", target="机主", text="Question for this order only"))["status"] == "APPLIED"
    assert command(p.team, {"op": "next", "ticket": left})["waiting_for"] == workbench_roles.OWNER
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next", "ticket": "unknown"})
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next", "ticket": right, "answer": claim})
    assert take(p, "seat-1", claim, ticket=right)["phase"] == "RUNNING"
    assert take(p, "seat-1", dict(action="submit", summary="Web split", split=split()), ticket=right)["phase"] == "SUBMITTED"
    assert take(p, "seat-12", dict(action="review", conclusion="CHANGES_REQUESTED", reason="revise this split"),
                ticket=right)["phase"] == "RETURNED"
    assert set(p.called[-1]["designs"]) == {"Web"}
    assert set(p.called[-1]["interfaces"]) == {"Cards", "Storage"}
    assert all(set(contract) == {"contract", "dependency"} for contract in p.called[-1]["interfaces"].values())
    assert p.called[-1]["responsibility"] == "mission"
    assert take(p, "seat-2", claim, ticket=last)["phase"] == "RUNNING"
    assert [o["phase"] for o in board(p)["orders"]] == ["RUNNING", "RETURNED", "RUNNING"]
    assert command(p.team, {"op": "next"})["waiting_for"] == workbench_roles.OWNER


def test_hello_summarizes_worker_file_boundaries_before_raw_evidence(monkeypatch):
    from services.control_plane import windows_consent
    fields = {}
    monkeypatch.setattr(windows_consent, "_confirm", lambda db, expected, title, details: fields.update(details=details))
    iteration = dict(id="v2", workspace="rounds/v2", sources={"site/approved.js":"sha"},
                     branches=[dict(key="ui", title="界面", minimum=2, workers=["one","two","three"])])
    shown = dict(project_id="p", version=5, digest="abcdef", control_reports={"one": {}}, iteration=iteration)
    windows_consent.verify(None, shown, SimpleNamespace(action="approve"), None)
    summary = fields["details"].split("\r\n{")[0]
    assert all(term in summary for term in ("rounds/v2/ui/", "2 至 3 名 Worker", "site/approved.js", "禁止联网", "不再重复验证"))


def test_second_iteration_returns_its_own_validated_kickoff_report(finished, monkeypatch):
    import json
    from services.control_plane.host import read_kickoff_report

    p = finished
    before = json.loads(read_kickoff_report(p.pid, "metadata").body)
    approved(p, monkeypatch)
    current = p.db.get("projects", p.pid)["metadata"]["kickoff_report"]["revision"]
    assert before["revision"] != current
    assert json.loads(read_kickoff_report(p.pid, "metadata").body)["revision"] == current
    assert current[:12] in read_kickoff_report(p.pid).body.decode()
