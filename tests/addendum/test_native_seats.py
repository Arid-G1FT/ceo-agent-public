"""An isolated multi-generation fixture. No real user, credentials, project or model calls."""
import json
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from packages.contracts import schemas
from services.control_plane import native_team, windows_consent
from services.control_plane.host_common import fingerprint
from tests.addendum.test_native_gate_recovery import (
    CLAIM, ask, board, bound, checkpoint, command, delegated, developing, finished, interrupted, judge,
    native_checkpoint, native_receipt, native_reconnect, pending_correction, pilot, ready, returned, state,
    submit, take, write,
)


def configure(p, monkeypatch):
    ids, proposal = pending_correction(p, monkeypatch)
    team = p.team
    team.desktop.account_status = lambda: "CACHED_CHATGPT"
    del team.live  # Use the real Controller liveness check with the fixture transport.
    team.broker = SimpleNamespace(epoch=lambda: "supervisor")
    team.client.live = lambda: True
    closed = []
    team.client.close = lambda: closed.append("old")

    def fresh(candidate, db, n, managers, total):
        assert (n, managers, total) == (12, 3, 13)
        assert candidate.broker is team.broker
        previous = team.client, team.actors
        team.connect_iteration(db, managers, n - managers)
        candidate.actors, candidate.client = team.actors, team.client
        candidate.client.live = lambda: True
        candidate.client.close = lambda: closed.append(candidate.launch_ref)
        team.client, team.actors = previous

    monkeypatch.setattr(native_team.Controller, "_create_seats", fresh)
    monkeypatch.setenv("CEO_AGENT_CORRECTION", json.dumps(proposal))
    pin = fingerprint([team.pid, team.instance, proposal["approval"], proposal["task"]])
    return ids, proposal, closed, pin


def owner(p, action, digest):
    return p.team.act(p.db, native_team.Command(action=action, digest=digest), None)


def renew(p, digest):
    return command(p.team, {"op": "renew_seats", "ticket": digest})


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
def test_same_role_opt_in_is_narrow_revocable_and_preserves_completed_authors(ready, developing, monkeypatch):
    p = developing
    ids, proposal, closed, pin = configure(p, monkeypatch)
    target, gate, joint = ids[7], ids[8], ids[12]
    team = p.team
    initial = state(p)
    monkeypatch.setenv("CEO_AGENT_TEMPORARY_SEATS", "foreign")
    simple = team.view(p.db)
    assert simple["status"] == "ORDERS_READY" and "temporary_option" not in simple
    monkeypatch.setenv("CEO_AGENT_TEMPORARY_SEATS", pin)
    offered = team.view(p.db)
    assert offered["digest"] == simple["digest"]
    opt = offered["temporary_option"]
    assert opt["digest"] != simple["digest"] and opt["policy"]["scope"] == pin
    assert opt["policy"]["expires_at"] == initial["spec"]["expires_at"]
    for action, value in (("resume_orders", opt["digest"]), ("resume_orders_temporary", simple["digest"])):
        with pytest.raises(HTTPException):
            owner(p, action, value)
    with monkeypatch.context() as m:
        def cancelled(*args):
            raise HTTPException(403, "cancelled")
        m.setattr(windows_consent, "_confirm", cancelled)
        with pytest.raises(HTTPException, match="cancelled"):
            owner(p, "resume_orders_temporary", opt["digest"])
        m.setattr(windows_consent, "_confirm", lambda *a: m.setattr(team.broker, "epoch", lambda: "different"))
        with pytest.raises(HTTPException):
            owner(p, "resume_orders_temporary", opt["digest"])
    assert len(p.prompts) == 3 and state(p) == initial
    grant = owner(p, "resume_orders_temporary", opt["digest"])
    assert grant == owner(p, "resume_orders_temporary", opt["digest"])
    assert grant["method"] == "WINDOWS_HELLO" and grant["temporary"] == opt["policy"]
    assert len(p.prompts) == 4 and "同岗自动接续" in p.prompts[-1][-1] and opt["digest"][:12] in p.prompts[-1][-1]
    before, actors = state(p), list(team.actors)
    assert team.view(p.db)["temporary_seats"]["state"] == "ACTIVE"
    for attr, val in (("instance", "foreign"), ("root", str(uuid4())), ("build", "1" * 40)):
        with monkeypatch.context() as m, pytest.raises(HTTPException):
            m.setattr(team, attr, val)
            renew(p, grant["digest"])
    with monkeypatch.context() as m, pytest.raises(HTTPException):
        m.setattr(team.broker, "epoch", lambda: "different")
        renew(p, grant["digest"])
    with monkeypatch.context() as m:
        m.setattr(schemas, "now", lambda: datetime.fromisoformat(grant["expires_at"]) + timedelta(seconds=1))
        assert team.view(p.db)["temporary_seats"]["state"] == "EXPIRED"
        with pytest.raises(HTTPException):
            renew(p, grant["digest"])
    with pytest.raises(HTTPException):
        renew(p, "a" * 64)
    with pytest.raises(HTTPException):
        command(team, {"op": "renew_seats", "ticket": grant["digest"], "answer": {"actors": actors}})
    with monkeypatch.context() as m, pytest.raises(HTTPException):
        m.setattr(team.client, "account_failure", "ACCOUNT_CHANGED", raising=False)
        renew(p, grant["digest"])
    with monkeypatch.context() as m, pytest.raises(HTTPException):
        m.setenv("CEO_AGENT_TEMPORARY_SEATS", "other-project")
        renew(p, grant["digest"])
    assert state(p) == before and not closed

    renewed = renew(p, grant["digest"])
    assert renewed["status"] == "RECONNECTED" and renewed["digest"] != grant["digest"]
    assert renewed == renew(p, grant["digest"])
    assert team.actors[0] == actors[0] and not set(team.actors[1:]) & set(actors)
    assert closed == ["old"] and len(p.prompts) == 4
    after = state(p)
    work = after["engineering"]
    assert work["execution_link"] == grant and work["execution"] == before["engineering"]["execution"]
    assert work["receipt"] == initial["engineering"]["receipt"] and work["correction_history"] == before["engineering"]["correction_history"]
    assert all(after["bindings"][k] == before["bindings"][k] for k in grant["frozen"])
    assert {tid for tid in after["bindings"] if after["bindings"][tid] != before["bindings"][tid]} == {target, gate, joint}
    assert native_reconnect.current(after)["method"] == "DELEGATED_SAME_ROLE"
    assert team.view(p.db)["temporary_seats"]["rotations"] == 1
    snap = native_checkpoint.capture(p.db, team)
    native_checkpoint.restore(p.db, team, team.client, snap)
    for name in ("actors", "previous", "proofs", "turns", "digest"):
        changed = deepcopy(after)
        changed["engineering"]["seat_links"][0][name] = "tampered"
        with pytest.raises(HTTPException):
            native_reconnect.validate(p.db, changed)
    changed = deepcopy(before)
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, changed)
    first_board = board(p)
    assert first_board["orders"][7]["receiver"] == team.actors[7]
    seat = "seat-6"
    assert take(p, seat, CLAIM, ticket=target)["phase"] == "RUNNING"
    with pytest.raises(HTTPException):
        renew(p, renewed["digest"])
    ask(p, seat, "根协调者", "lead")
    [answered] = state(p)["engineering"]["messages"].values()
    assert answered["status"] == "CLOSED"
    assert take(p, seat, dict(action="files", read=[dict(path=proposal["path"])]), ticket=target)["status"] == "APPLIED"
    assert write(p, seat, "web/lessons/a.js", "outside", ticket=target)["status"] == "REJECTED"
    assert write(p, seat, "web/index.js", "corrected", ticket=target)["status"] == "APPLIED"
    assert take(p, seat, submit("corrected"), ticket=target)["phase"] == "SUBMITTED"
    with pytest.raises(HTTPException):
        renew(p, renewed["digest"])
    assert judge(p, target) == "DONE"
    signed = state(p)
    from services.control_plane import native_seats
    attempt = p.db.get("tasks", target)["attempt_ids"][-1]
    fetch = p.db.get
    for incorrect in (grant["correction"]["prior_review"], None):
        def wrong_review(table, key):
            row = fetch(table, key)
            if table == "attempts" and key == attempt:
                return dict(row, review_id=incorrect)
            return row

        with monkeypatch.context() as m, pytest.raises(HTTPException):
            m.setattr(p.db, "get", wrong_review)
            native_seats._checkpoint(p.db, team, signed)
    team.client.live = lambda: False
    team.client.account_failure = "CONNECTION_UNAVAILABLE"
    second = command(team, {"op": "next", "ticket": gate})
    assert second["status"] == "RECONNECTED" and second["digest"] != renewed["digest"]
    assert len(p.prompts) == 4 and len(closed) == 2
    updated = state(p)
    assert updated["bindings"][target] == signed["bindings"][target]
    assert updated["engineering"]["execution"] == signed["engineering"]["execution"]
    assert native_receipt.execution_channel(updated["engineering"], target)["digest"] == renewed["digest"]
    assert native_receipt.execution_channel(updated["engineering"], gate)["digest"] == second["digest"]
    view = board(p)
    assert view["orders"][7]["phase"] == "DONE"
    [archived] = [q for q in view["archived_messages"] if q["id"] == answered["id"]]
    assert {k: archived[k] for k in answered} == answered and archived["from_role"] == first_board["roles"][answered["sender"]]
    with pytest.raises(HTTPException):
        renew(p, grant["digest"])
    status = team.view(p.db)["temporary_seats"]
    with pytest.raises(HTTPException):
        owner(p, "stop_temporary", grant["digest"])
    owner(p, "stop_temporary", status["stop_digest"])
    assert team.view(p.db)["temporary_seats"]["state"] == "STOPPED" and len(p.prompts) == 5
    with pytest.raises(HTTPException):
        renew(p, second["digest"])
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, updated)
    for tid, actor in [(gate, "seat-1"), (joint, "seat-0")]:
        assert take(p, actor, CLAIM, ticket=tid)["phase"] == "RUNNING"
        if tid == joint:
            ask(p, actor, "根协调者", "lead")
        assert take(p, actor, submit("retested"), ticket=tid)["phase"] == "SUBMITTED"
        assert judge(p, tid) == "DONE"
    assert board(p)["project_status"] == "COMPLETED"
    assert team.view(p.db)["temporary_seats"]["state"] == "ENDED"
    with pytest.raises(HTTPException):
        renew(p, second["digest"])
    native_receipt.history(p.db, state(p), checkpoint=True)
    completed = state(p)
    from tests.addendum.test_engineering_iteration import request
    next_round = request()
    next_round["answer"].update(id="third", sources=[proposal["path"]])
    connect = team.connect_iteration

    def seats(db, count, workers):
        connect(db, count, workers)
        team.client.live = lambda: True

    team.connect_iteration = seats
    command(team, next_round)
    new = state(p)
    assert new["project_id"] == p.pid and new["stage"] == "BASELINE" and not new["bindings"]
    assert not {"receipt", "execution_link", "seat_links", "seat_stop"}.intersection(new["engineering"])
    assert new["prior_rounds"][-1]["original"]["engineering"] == completed["engineering"]
    with pytest.raises(HTTPException):
        renew(p, second["digest"])


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
def test_stop_preserves_an_interrupted_unsettled_reservation(ready, developing, monkeypatch):
    p = developing
    ids, _, closed, pin = configure(p, monkeypatch)
    monkeypatch.setenv("CEO_AGENT_TEMPORARY_SEATS", pin)
    offer = p.team.view(p.db)["temporary_option"]
    grant = owner(p, "resume_orders_temporary", offer["digest"])

    def disconnect(packet):
        raise HTTPException(503, "no terminal event")

    with pytest.raises(HTTPException, match="no terminal event"):
        take(p, "seat-6", CLAIM, ticket=ids[7], during=disconnect)
    before = state(p)
    reservation = before["engineering"]["execution"][-1]
    assert reservation["status"] == "RESERVED"
    with pytest.raises(HTTPException):
        renew(p, grant["digest"])
    p.team.client.account_failure = "ACCOUNT_CHANGED"
    p.team.client.live = lambda: False
    status = p.team.view(p.db)["temporary_seats"]
    assert status["state"] == "UNAVAILABLE"
    receipt = owner(p, "stop_temporary", status["stop_digest"])
    after = state(p)
    assert after["engineering"]["execution"] == before["engineering"]["execution"]
    assert not closed and p.team.view(p.db)["temporary_seats"]["state"] == "STOPPED"
    native_reconnect.validate(p.db, after)
    assert receipt["pending"] == reservation["key"]
    with pytest.raises(HTTPException):
        renew(p, grant["digest"])
    with pytest.raises(HTTPException):
        native_receipt.history(p.db, after, checkpoint=True)
    changed = deepcopy(after)
    changed["engineering"]["seat_stop"]["pending"] = "other"
    with pytest.raises(HTTPException):
        native_reconnect.validate(p.db, changed)


def test_lost_supervisor_does_not_offer_or_enable_seats(monkeypatch):
    from services.control_plane import native_seats

    def lost():
        raise OSError("private connection closed")

    state = dict(project_id="p", authorization="auth", spec={"expires_at": "2099-01-01T00:00:00+00:00"})
    shown = dict(approval="receipt", instance="local", correction={"task": "order"}, digest="ordinary")
    monkeypatch.setenv("CEO_AGENT_TEMPORARY_SEATS", fingerprint(["p", "local", "receipt", "order"]))
    team = SimpleNamespace(broker=SimpleNamespace(epoch=lost), closed=False, login=None)
    assert not native_seats.option(team, state, shown)
    assert not native_seats._enabled(team, {"scope": fingerprint(["p", "local", "receipt", "order"]), "epoch": "old"})


@pytest.mark.parametrize("field, changed", [
    ("model", "larger"), ("tools", ["files", "network"]), ("workspace", "new"), ("permission_coverage", "FULL"),
])
def test_changed_declaration_denies_delegation(monkeypatch, field, changed):
    from services.control_plane import native_seat_history as history

    old = dict(identity={"agent_id": "author", "harness": "codex"}, model="original",
               tools=["files"], workspace="old", permission_coverage="PARTIAL")
    new = dict(old, identity={"agent_id": "fresh", "harness": "codex"})
    source = dict(roles=[dict(role="worker", actor="a", declaration=fingerprint(old))], actors=["a"])
    monkeypatch.setattr(history, "participant", lambda db, key: {"a": old, "b": new}[key])
    assert history.roles(None, source, ["b"])[0]["previous"] == "a"
    new[field] = changed
    with pytest.raises(HTTPException, match="permissions changed"):
        history.roles(None, source, ["b"])



def test_only_a_transport_loss_allows_rechecking_the_original_sealed_account(monkeypatch):
    from services.control_plane import native_seats

    pin = "process-pin"
    monkeypatch.setenv("CEO_AGENT_TEMPORARY_SEATS", pin)
    team = SimpleNamespace(broker=SimpleNamespace(epoch=lambda: "old"), closed=False, login=None, account_failure=None,
                           client=SimpleNamespace(account_failure="CONNECTION_UNAVAILABLE"), live=lambda: False)
    policy = dict(scope=pin, epoch="old")
    assert native_seats._enabled(team, policy)
    for failure in ("ACCOUNT_CHANGED", "ACCOUNT_UNVERIFIABLE", "SIGN_IN_REQUIRED", "OTHER_AUTH"):
        team.client.account_failure = failure
        assert not native_seats._enabled(team, policy)


def test_activation_requires_the_actual_owner_link():
    forged = {"engineering": {"seat_links": [{"actors": ["outsider"]}]}}
    with pytest.raises(HTTPException):
        native_reconnect.current(forged)


@pytest.mark.parametrize("ready,developing", [("uncapped", "interrupted_review")], indirect=True)
def test_paused_dispatch_retains_original_seats_and_rechecks_during_replacement(
        ready, developing, monkeypatch, tmp_path):
    from services.control_plane.native_run import Driver
    from tests.addendum.test_owner_session import install, tab

    p = developing
    _, _, closed, pin = configure(p, monkeypatch)
    team = p.team
    monkeypatch.setenv("CEO_AGENT_TEMPORARY_SEATS", pin)
    grant = owner(p, "resume_orders_temporary", team.view(p.db)["temporary_option"]["digest"])
    previous = team.client, list(team.actors), team.launch_ref
    team.driver = Driver(team)
    command(team, {"op": "run", "ticket": board(p)["dispatch_ticket"]})
    api = install(tmp_path, p.instance, team)
    window = tab()
    url = "/api/v1/workbench/projects/" + p.pid
    monkeypatch.setattr(windows_consent, "unlock", lambda *a: None)
    assert api.post(url + "/unlock", headers=window).status_code == 200

    def control(action):
        key = board(p)["dispatch"]["control"]
        return api.post(url + "/dispatch", headers=window, json=dict(action=action, control=key)).json()

    paused = control("pause")
    assert paused["status"] == "PAUSED"
    saved = state(p)
    with pytest.raises(HTTPException, match="paused dispatch"):
        renew(p, grant["digest"])
    assert state(p) == saved and not closed and (team.client, team.actors, team.launch_ref) == previous
    assert control("resume")["status"] == "RUNNING"
    fresh = native_team.Controller._create_seats

    def pause_during_creation(candidate, *args):
        fresh(candidate, *args)
        assert control("pause")["status"] == "PAUSED"

    monkeypatch.setattr(native_team.Controller, "_create_seats", pause_during_creation)
    with pytest.raises(HTTPException, match="paused dispatch"):
        renew(p, grant["digest"])
    assert len(closed) == 1 and "old" not in closed
    assert (team.client, team.actors, team.launch_ref) == previous
    assert not state(p)["engineering"].get("seat_links")
    assert control("resume")["status"] == "RUNNING"
    assert saved["engineering"]["execution"] == state(p)["engineering"]["execution"]
