"""Isolated native seats only. No access to a desktop, service account or production files."""
from datetime import datetime, timedelta

from fastapi import HTTPException
import pytest

from services.control_plane import local_workbench, native_reconnect, native_team, windows_consent
from services.control_plane.codex_session import thread_request
from services.control_plane.native_planning import command
from tests.addendum.test_delegation import split
from tests.addendum.test_engineering_iteration import finished
from tests.addendum.test_native_delegation import approved, ask, ready, review
from tests.addendum.test_native_execution import board, state, submit, take
from tests.addendum.test_reviewed_dispatch import pilot


CLAIM = dict(action="claim", start=True)
PROPOSAL = dict(action="submit", summary="lead-authored text proposal", split=split())


def test_thread_policy_allows_internal_proposals_only():
    request = thread_request("empty", "sol")
    rules = request["developerInstructions"]
    assert "No delegation" not in rules
    assert "split" in rules and "independent review" in rules and "Kernel alone" in rules
    assert "Never spawn" in rules and request["dynamicTools"] == [] and request["runtimeWorkspaceRoots"] == []
    assert not request["useSearchMcp"] and request["isolatedDynamicTools"]


@pytest.fixture
def interrupted(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    rows = board(p)["orders"]
    for i in range(3):
        assert take(p, f"seat-{i}", CLAIM, ticket=rows[i]["task_id"])["phase"] == "RUNNING"
    ask(p, "seat-0", "Web负责人", "seat-1")
    assert take(p, "seat-0", submit("draft refused"))["status"] == "REJECTED"
    tid = rows[1]["task_id"]
    assert take(p, "seat-1", PROPOSAL, ticket=tid)["phase"] == "SUBMITTED"
    r = board(p)["orders"][1]
    command(p.team, dict(op="message", answer=dict(action="return_order", task_id=tid, attempt_id=r["attempt_id"],
                                                  key="change", text="Specify accessible materials")))
    assert take(p, "seat-12", dict(action="review", conclusion="CHANGES_REQUESTED",
                                  reason="No usable view switch"), ticket=tid)["phase"] == "RETURNED"
    p.original = state(p)
    p.old_actors = p.team.actors.copy()
    p.expiry = max(datetime.fromisoformat(p.db.get("attempts", o["attempt_id"])["lease_expires_at"])
                   for o in board(p)["orders"] if o["phase"] == "RUNNING")
    p.team.connect_iteration(p.db, 3, 9)
    p.team.launch_ref = "reconnected"
    p.team.build = "7" * 40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", p.team.build)
    return p


def after_expiry(p, monkeypatch):
    from packages.contracts import schemas
    monkeypatch.setattr(schemas, "now", lambda: p.expiry + timedelta(seconds=1))


def test_new_seats_resume_only_expired_or_returned_missions(interrupted, monkeypatch):
    p = interrupted
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, state(p))
    after_expiry(p, monkeypatch)
    view, bindings = native_reconnect.offer(p.db, p.team, state(p))
    assert view["mission_recovery"] and len(view["controls"]) == 9 and len(view["expired"]) == 2
    assert set(bindings) == set(p.original["bindings"])
    prompts = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: prompts.append(a))
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, "a"*64, None)
    assert state(p) == p.original and not prompts
    saved = native_reconnect.accept(p.db, p.team, view["digest"], None)
    assert saved == native_reconnect.accept(p.db, p.team, view["digest"], None)
    assert len(prompts) == 1 and "原工单" in prompts[0][-1]
    current = state(p)
    for key in ("spec", "authorization", "calls", "proposal", "decision", "approval", "prior_rounds"):
        assert current[key] == p.original[key]
    for key in ("iteration", "scope", "execution", "receipt", "succession", "returns"):
        assert current["engineering"][key] == p.original["engineering"][key]
    assert current["engineering"]["initial_bindings"] == p.original["bindings"]
    assert set(current["bindings"]) == set(p.original["bindings"])
    for aid in view["expired"]:
        old = p.db.get("attempts", aid)
        assert old["status"] == "CANCELLED" and not old["lease_expires_at"] and not old.get("review_id")
    from services.control_plane import workbench_roles
    from services.control_plane.planning import delivery
    archived = workbench_roles.board(p.db, p.pid, workbench_roles.OWNER)["archived_messages"]
    assert any(a["from_role"] == "Cards负责人" and a["to_role"] == "Web负责人" for a in archived)
    rows = board(p)["orders"]
    for row, former in zip(rows, p.old_actors[1:4], strict=True):
        with pytest.raises(HTTPException):
            delivery.authority(p.db, p.db.get("tasks", row["task_id"]), former)
    assert [o["phase"] for o in rows] == ["DISPATCHED", "RETURNED", "DISPATCHED"]
    assert all(o["receiver"] == p.team.actors[i+1] != p.old_actors[i+1] for i, o in enumerate(rows))
    for i in range(3):
        assert take(p, f"seat-{i}", CLAIM)["phase"] == "RUNNING"
        if i == 1:
            assert "No usable view switch" in str(p.called[-1]["findings"])
        assert take(p, f"seat-{i}", PROPOSAL)["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert len(board(p)["orders"]) == 13
    from services.control_plane import native_checkpoint
    from services.control_plane.planning import iteration
    snapshot = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, snapshot)
    view = iteration.view(p.db, state(p))
    assert [b["manager"] for b in view["branches"]] == p.team.actors[1:4]
    assert {b["design_author"] for b in view["branches"]} == {d["actor"] for d in view["designs"].values()}
    for index, branch in enumerate(("cards", "web", "storage")):
        for slot, name in ((2, "lessons/a.js"), (1, "index.js")):
            worker = f"seat-{2 + index * 3 + slot}"
            assert take(p, worker, CLAIM)["phase"] == "RUNNING"
            path = f"rounds/second/{branch}/{name}"
            reply = dict(action="files", write=[dict(path=path, content=worker)])
            assert take(p, worker, reply)["status"] == "APPLIED"
            assert take(p, worker, submit(worker))["phase"] == "SUBMITTED"
            assert review(p)["phase"] == "DONE"
        lead = f"seat-{index}"
        assert take(p, lead, CLAIM)["phase"] == "RUNNING"
        assert take(p, lead, submit(branch))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert take(p, "seat-0", CLAIM)["phase"] == "RUNNING"
    ask(p, "seat-0", "根协调者", "lead")
    assert take(p, "seat-0", submit("integration"))["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"
    assert board(p)["project_status"] == "COMPLETED" and len(prompts) == 1
    from services.control_plane import system_ops
    with p.db.connect() as conn:
        system_ops.verify_references(system_ops.snapshot_records(conn))


def test_recovery_blocks_changed_evidence_and_unapproved_actions(interrupted, monkeypatch):
    from copy import deepcopy
    p = interrupted
    after_expiry(p, monkeypatch)
    original = state(p)
    for path, value in (
        (("revoked",), True),
        (("engineering", "iteration", "workspace"), "rounds/unapproved"),
        (("engineering", "receipt", "digest"), "0"*64),
        (("engineering", "execution", 0, "charged"), 777),
        (("engineering", "delegated"), {"worker": {}}),
        (("engineering", "messages"), {"unanswered": {"status": "RECORDED"}}),
        (("engineering", "scope"), "different authority"),
        (("engineering", "execution_link"), {"actors": []}),
        (("holds",), {"task": "stop"}),
    ):
        case = deepcopy(original)
        container = case
        for part in path[:-1]:
            container = container[part]
        container[path[-1]] = value
        with pytest.raises(HTTPException):
            native_reconnect.offer(p.db, p.team, case)
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next"})
    old = p.team.actors[2]
    p.team.actors[2] = p.old_actors[2]
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, original)
    p.team.actors[2] = old
    shown, _ = native_reconnect.offer(p.db, p.team, original)
    aid = next(iter(shown["expired"]))

    def reject(*args):
        raise HTTPException(422, "cancelled")

    monkeypatch.setattr(windows_consent, "_confirm", reject)
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert state(p) == original and p.db.get("attempts", aid)["status"] == "RUNNING"

    def change(*args):
        p.db.update("attempts", aid, {"fencing_token": "rotated-during-confirmation"})

    monkeypatch.setattr(windows_consent, "_confirm", change)
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert state(p) == original and p.db.get("attempts", aid)["status"] == "RUNNING"


def test_recovery_only_before_any_delegation(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    assert take(p, "seat-0", CLAIM)["phase"] == "RUNNING"
    assert take(p, "seat-0", PROPOSAL)["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"
    assert take(p, "seat-4", CLAIM, ticket=board(p)["orders"][3]["task_id"])["phase"] == "RUNNING"
    p.team.launch_ref = "different-launch"
    with pytest.raises(HTTPException):
        native_reconnect.checkpoint(p.db, p.team, state(p))


@pytest.mark.parametrize("failure", ["SIGN_IN_REQUIRED", "ACCOUNT_CHANGED", "CONNECTION_UNAVAILABLE"])
def test_expired_mission_retries_browser_only_after_account_requires_it(interrupted, monkeypatch, failure):
    from types import SimpleNamespace
    from services.control_plane.codex_account import AccountCheckFailure

    p = interrupted
    after_expiry(p, monkeypatch)
    before = state(p)
    team = native_team.Controller(SimpleNamespace(sha=p.team.desktop.sha, account_status=lambda: "CACHED_CHATGPT"),
                                  p.pid, p.team.build, p.instance, p.team.root)

    def denied():
        raise AccountCheckFailure(failure)

    team.broker = SimpleNamespace(open=denied)
    calls = []
    monkeypatch.setattr(native_team, "BrowserLogin",
                        lambda _: calls.append(True) or SimpleNamespace(window="handle", attempt="attempt"))
    monkeypatch.setattr(native_team, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))

    def connect():
        view = team.view(p.db)
        assert view["orders_pending"] and view["can_connect"]
        req = native_team.Command(action="connect", digest=view["digest"])
        return team.act(p.db, req, None, window=("127.0.0.1:7100", p.pid, "original"))

    assert connect()["status"] == "CONNECTING" and not calls
    team._wait(p.db, None)
    assert team.view(p.db)["account"]["failure"] == failure and not calls
    retry = connect()
    if failure == "SIGN_IN_REQUIRED":
        assert retry["status"] == "SIGN_IN_BROWSER" and retry["open"] == "handle" and len(calls) == 1
    else:
        assert retry["status"] == "CONNECTING" and not calls
    assert state(p) == before and not team.actors and not team.client


def test_returned_original_must_survive_confirmation(interrupted, monkeypatch, tmp_path):
    from pathlib import Path

    p = interrupted
    after_expiry(p, monkeypatch)
    shown, _ = native_reconnect.offer(p.db, p.team, state(p))
    tid = next(t for t in state(p)["bindings"] if p.db.get("tasks", t)["status"] == "UNVERIFIED")
    [aid] = p.db.get("tasks", tid)["attempt_ids"]
    [artifact] = p.db.get("attempts", aid)["artifact_ids"]
    path = Path(p.db.get("artifacts", artifact)["storage_path"])
    assert path.resolve().parent == (tmp_path / "artifacts").resolve()
    saved = path.with_suffix(".unavailable")
    path.rename(saved)
    with pytest.raises(HTTPException):
        native_reconnect.offer(p.db, p.team, state(p))
    saved.rename(path)
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: path.write_bytes(b"changed"))
    with pytest.raises(HTTPException):
        native_reconnect.accept(p.db, p.team, shown["digest"], None)
    assert state(p) == p.original
    assert all(p.db.get("attempts", a)["status"] == "RUNNING" for a in shown["expired"])


def test_controller_opens_only_the_original_iteration_shape(interrupted, monkeypatch):
    p = interrupted
    after_expiry(p, monkeypatch)
    calls = []
    p.team._require_profile = lambda: None
    p.team._create_seats = lambda db, n, managers, total: calls.append((n, managers, total))
    p.team.closed = False
    native_team.Controller._open(p.team, p.db)
    assert calls == [(12, 3, 13)]
