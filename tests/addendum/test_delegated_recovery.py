"""Synthetic transport, isolated database and files only. No real identities or approval."""
from copy import deepcopy

from fastapi import HTTPException
import pytest

from services.control_plane import (local_workbench, native_checkpoint, native_reconnect,
                                    native_team, windows_consent, workbench_roles)
from services.control_plane.codex_session import thread_request
from services.control_plane.native_planning import command
from services.control_plane.planning import delivery, iteration
from tests.addendum.test_engineering_iteration import finished
from tests.addendum.test_native_delegation import approved, ask, ready, review
from tests.addendum.test_native_execution import board, state, submit, take
from tests.addendum.test_native_mission_recovery import CLAIM, PROPOSAL, after_expiry, interrupted
from tests.addendum.test_reviewed_dispatch import pilot


def test_seat_can_request_kernel_only_files_without_external_actions():
    req = thread_request("empty", "sol")
    instructions = req["developerInstructions"]
    assert all(word in instructions for word in ("claim", "start", "files", "submit", "internal", "Kernel"))
    assert "Never spawn" in instructions and "external actions" in instructions
    assert "independent review" in instructions and "credentials" in instructions
    assert req["permissions"] == "ceo_isolated" and not req["dynamicTools"] and not req["runtimeWorkspaceRoots"]


def dispatch(p, seats=(0, 1, 2)):
    for i in seats:
        seat = f"seat-{i}"
        assert take(p, seat, CLAIM)["phase"] == "RUNNING"
        if not i:
            ask(p, seat, "Web负责人", "seat-1")
            assert take(p, seat, PROPOSAL)["phase"] == "SUBMITTED"
            assert review(p, False)["phase"] == "RETURNED"
            assert take(p, seat, CLAIM)["phase"] == "RUNNING"
        assert take(p, seat, PROPOSAL)["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert len(board(p)["orders"]) == 13
    p.dispatched = state(p)
    p.outgoing = p.team.actors.copy()


def reconnect(p, monkeypatch):
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref = "after-dispatch"
    p.team.build = "8"*40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    p.prompts = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: p.prompts.append(a))


@pytest.fixture
def delegated(interrupted, monkeypatch):
    p = interrupted
    after_expiry(p, monkeypatch)
    first, _ = native_reconnect.offer(p.db, p.team, state(p))
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: None)
    native_reconnect.accept(p.db, p.team, first["digest"], None)
    dispatch(p)
    reconnect(p, monkeypatch)
    return p


def test_roles_continue_unclaimed_work_without_replacing_accepted_authors(delegated):
    p = delegated
    first = p.dispatched["engineering"]["execution_link"]
    old = p.dispatched["bindings"]
    before = list(old)[:3]
    shown, bindings = native_reconnect.offer(p.db, p.team, state(p))
    assert shown["worker_recovery"] and not shown["expired"] and shown["previous"] == first["digest"]
    assert len(shown["orders"]) == 13 and sum(row["completed"] for row in shown["orders"]) == 3
    assert set(bindings) == set(old) and {k for k in old if old[k] == bindings[k]} == set(before)
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next"})
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, first["digest"], None)
    assert state(p) == p.dispatched and not p.prompts
    saved = native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert native_reconnect.accept(p.db, p.team, shown["digest"], None) == saved
    assert len(p.prompts) == 1 and "未领取" in p.prompts[0][-1] and "不重新派单" in p.prompts[0][-1]
    now = state(p)
    for key in ("prior_rounds", "spec", "authorization", "calls", "proposal", "decision", "approval", "activation"):
        assert now[key] == p.dispatched[key]
    work = now["engineering"]
    for key in ("initial_bindings", "receipt", "execution", "iteration", "scope", "succession", "returns"):
        assert work[key] == p.dispatched["engineering"][key]
    assert work["dispatch_history"]["link"] == first and work["dispatch_history"]["bindings"] == old
    view = iteration.view(p.db, now)
    assert [b["split_author"] for b in view["branches"]] == p.outgoing[1:4]
    assert [b["manager"] for b in view["branches"]] == p.team.actors[1:4]
    owner = workbench_roles.board(p.db, p.pid, workbench_roles.OWNER)
    assert len(owner["archived_messages"]) == 2
    assert all(row["from_role"] == "Cards负责人" for row in owner["archived_messages"])
    assert [o["task_id"] for o in owner["orders"]] == list(old)
    assert [o["receiver"] for o in owner["orders"][:3]] == p.outgoing[1:4]
    assert not set(p.outgoing[1:]).intersection(workbench_roles.roster(now))
    for tid in list(old)[3:]:
        task = p.db.get("tasks", tid)
        with pytest.raises(HTTPException):
            delivery.authority(p.db, task, old[tid]["handoff"]["receiver"])
        delivery.authority(p.db, task, bindings[tid]["handoff"]["receiver"])
    snapshot = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, snapshot)
    for i, branch in enumerate(("cards", "web", "storage")):
        for slot, file in ((2, "lessons/a.js"), (1, "index.js")):
            who = f"seat-{2 + 3*i + slot}"
            assert take(p, who, CLAIM)["phase"] == "RUNNING"
            path = f"rounds/second/{branch}/{file}"
            assert take(p, who, dict(action="files", write=[dict(path=path, content=who)]))["status"] == "APPLIED"
            assert take(p, who, submit(who))["phase"] == "SUBMITTED"
            assert review(p)["phase"] == "DONE"
        assert take(p, f"seat-{i}", CLAIM)["phase"] == "RUNNING"
        assert take(p, f"seat-{i}", submit(branch))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert take(p, "seat-0", CLAIM)["phase"] == "RUNNING"
    ask(p, "seat-0", "根协调者", "lead")
    assert take(p, "seat-0", submit("integration"))["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"
    assert board(p)["project_status"] == "COMPLETED" and len(p.prompts) == 1


def test_dispatch_uses_the_designated_integration_manager_even_when_plan_tasks_are_reordered(finished, monkeypatch):
    from tests.addendum import test_native_delegation as source

    p = finished
    original = source.proposal

    def reordered(*args):
        plan = original(*args)
        items = plan["plan"]["tasks"]
        items[0], items[1] = items[1], items[0]
        return plan

    monkeypatch.setattr(source, "proposal", reordered)
    approved(p, monkeypatch)
    dispatch(p, seats=(1, 0, 2))
    reconnect(p, monkeypatch)
    order_ids = list(p.dispatched["bindings"])
    join = order_ids[-1]
    assert p.dispatched["engineering"]["delegated"][join]["parent_task"] == order_ids[1]
    changed = deepcopy(p.dispatched)
    changed["engineering"]["delegated"][join]["parent_task"] = order_ids[0]
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, changed)
    shown, _ = native_reconnect.offer(p.db, p.team, state(p))
    native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert board(p)["orders"][-1]["receiver"] == p.team.actors[1]
    native_checkpoint.capture(p.db, p.team)


def test_direct_dispatch_is_also_eligible_but_never_twice(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    dispatch(p)
    reconnect(p, monkeypatch)
    view, _ = native_reconnect.offer(p.db, p.team, state(p))
    assert view["worker_recovery"] and view["previous"] == p.dispatched["engineering"]["succession"]["digest"]
    native_reconnect.accept(p.db, p.team, view["digest"], None)
    native_checkpoint.capture(p.db, p.team)
    p.team.launch_ref = "not-another-replacement"
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, state(p))
    assert len(p.prompts) == 1


def test_dispatch_guard_closes_before_changed_work_or_unsettled_evidence(delegated, tmp_path):
    p = delegated
    original = state(p)
    tid = list(original["bindings"])[3]
    for path, value in (
        (("revoked",), True),
        (("holds",), {tid: "halt"}),
        (("engineering", "execution_link", "build"), p.team.build),
        (("engineering", "execution_link", "digest"), "e"*64),
        (("engineering", "execution", -1, "charged"), 98765),
        (("engineering", "delegated", tid, "slot"), 3),
        (("engineering", "receipt", "scope"), "extended"),
        (("engineering", "messages"), {"open": {"status": "RECORDED"}}),
        (("bindings", tid, "handoff", "receiver"), p.team.actors[1]),
        (("engineering", "acceptance_orders"), {}),
        (("engineering", "snapshot"), {}),
    ):
        changed = deepcopy(original)
        place = changed
        for k in path[:-1]:
            place = place[k]
        place[path[-1]] = value
        with pytest.raises(HTTPException):
            native_reconnect.offer(p.db, p.team, changed)
    worker = p.team.actors[4]
    p.team.actors[4] = p.old_actors[4]
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, original)
    p.team.actors[4] = worker
    active = tmp_path/"workspaces"/p.pid/"rounds"/"second"
    active.mkdir(parents=True)
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, original)
    assert state(p) == original and not p.prompts


def test_verified_claim_reminder_is_archived_only_after_consent(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    dispatch(p)
    tid = list(p.dispatched["bindings"])[3]
    reminder = workbench_roles.Message(action="request_claim", key="prior-request", task_id=tid)
    old = workbench_roles.message(p.db, p.pid, workbench_roles.OWNER, reminder)
    original = state(p)
    reconnect(p, monkeypatch)
    for field, value in (("sender", p.outgoing[1]), ("status", "RECORDED"), ("target", p.team.actors[4]),
                         ("task_id", "missing"), ("id", "unknown")):
        altered = deepcopy(original)
        altered["engineering"]["requests"][tid][field] = value
        with pytest.raises(HTTPException):
            native_reconnect.offer(p.db, p.team, altered)
    shown, _ = native_reconnect.offer(p.db, p.team, original)
    assert shown["retiring_requests"] == [tid]
    assert state(p) == original and not p.prompts
    native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert len(p.prompts) == 1 and "归档 1 条原领单提醒" in p.prompts[0][-1]
    assert state(p)["engineering"]["dispatch_history"]["requests"] == {tid: old}
    assert not board(p)["requests"] and p.db.get("tasks", tid)["attempt_ids"] == []
    assert workbench_roles.message(p.db, p.pid, workbench_roles.OWNER, reminder) == old
    assert not board(p)["requests"]


def test_confirmation_rechecks_unclaimed_orders_and_refuses_a_race(delegated, monkeypatch):
    p = delegated
    tid = list(state(p)["bindings"])[3]
    shown, _ = native_reconnect.offer(p.db, p.team, state(p))
    def claim(*args):
        p.db.update("tasks", tid, {"status": "IN_PROGRESS", "attempt_ids": ["concurrent"]})
    monkeypatch.setattr(windows_consent, "_confirm", claim)
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert state(p) == p.dispatched
