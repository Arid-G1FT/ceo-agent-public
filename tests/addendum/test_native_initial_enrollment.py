"""Synthetic native source conformance, not DSH/Windows user or real order evidence."""
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from services.control_plane import local_workbench, native_admission, native_initial, windows_consent
from services.control_plane.planning.engineering import register, revise


class FixtureDriver:
    harness = "dsh"

    def matches_roster(self, team, declarations):
        return team.match and [d["identity"]["agent_id"] for d in declarations] == team.agents

    def confirmed(self, team):
        return team.online


@pytest.fixture
def fresh(lab, monkeypatch):
    driver = FixtureDriver()
    monkeypatch.setattr(native_admission, "_DRIVERS", {**native_admission._DRIVERS, "dsh": driver})
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", "frozen-build")
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    db = lab.db
    reg = register(db, key="first", goal="Fixture graph and list")
    pid = reg["project_id"]
    revise(db, pid, reg["version"], "Preserve selection")
    names = ["lead", "manager", "worker", "reviewer"]
    actors = [lab.cap(s, harness="dsh")["capability_id"] for s in names]
    brief = {"mode": "OFFLINE", "lead": actors[0], "reviewer": actors[-1], "executors": actors[1:3],
             "materials": [{"id": "brief", "version": "1", "summary": "Private fixture content"}],
             "quality": "Independent real artifacts", "execution_tools": ["text", "files"],
             "execution_budget": {"requests": 10, "tokens": 8000},
             "budget": {"requests": 20, "tokens": 20000, "cash_micros": 0, "max_call_tokens": 500},
             "expires_at": (now() + timedelta(days=1)).isoformat(),
             "search_until": (now() + timedelta(hours=2)).isoformat(),
             "target": 1, "max_paths": 1, "duplicate_limit": 1, "roundtable": False}
    team = SimpleNamespace(mode="INITIAL", build="frozen-build", instance=local_workbench.identify(db),
                           pid=pid, launch_ref="launch", seat_verifier=driver, actors=actors, agents=names,
                           initial_brief_json=json.dumps(brief), online=True, match=True)
    team.bootstrap_manifest = lambda: {"project_id":pid, "instance":team.instance, "build":team.build,
        "launch_ref":team.launch_ref, "revision":2,
        "roles":[{"role":n, "sid":"session-"+n, "provider":"fixture-source", "model":"test-model", "effort":"fixture"}
                 for n in names]}
    return db, team


def _synthetic_funds(db, team, monkeypatch, *, hold=False, change_intent=False):
    """Only test fixture. Never install this peer into the actual service."""
    from services import control_plane
    flags = dict(approved=False, owner=0, confirmed=0, calls=[], consumed=0, index=[False]*len(team.actors))
    grant = "verified-grant-test"
    team.bootstrap_expires_at = (now()+timedelta(minutes=30)).isoformat()
    team.finish_bootstrap = lambda: flags.update(confirmed=flags["confirmed"]+1)
    def state(*args):
        rows = [{"index":i,"status":"OBSERVED" if done else "UNPROBED"} for i,done in enumerate(flags["index"])]
        status = "CONSUMED" if flags["consumed"] else "NO_GRANT" if not flags["approved"] else (
            "HELD" if hold and flags["calls"] else "ALL_OBSERVED" if all(flags["index"]) else "READY")
        return {"digest":grant, "status":status, "indices":rows, "expires_at":team.bootstrap_expires_at}
    def approve(_db,_team,*,digest,expires_at,consent_sha):
        assert digest==grant and not flags["approved"]
        flags.update(approved=True,owner=flags["owner"]+1,
                     intent=native_initial.proposed_intent(db,team)["digest"])
    def probe(_db,_team,index):
        assert flags["approved"] and not flags["index"][index]
        flags["calls"].append(index)
        if not hold:
            flags["index"][index] = True
    def consume(_db,_team,*,intent_digest):
        assert db._local.db.in_transaction and flags["approved"] and flags["owner"] == 1
        assert all(flags["index"]) and not flags["consumed"]
        if change_intent or intent_digest != flags["intent"]:
            raise HTTPException(403,"changed owner-approved intent")
        flags["consumed"]+=1
        return {"digest":grant,"intent_digest":intent_digest,"verified_at":now().isoformat()}
    peer = SimpleNamespace(bootstrap_state=state,preview=lambda *a,**kw:{"digest":grant,**kw},
                           approve=approve,probe=probe,consume_initial=consume)
    monkeypatch.setattr(control_plane,"native_bootstrap_meter",peer,raising=False)
    monkeypatch.setattr(windows_consent,"_confirm",lambda *a:pytest.fail("second confirmation not allowed"))
    return flags


def test_scoped_bootstrap_offline_fixture_once_no_auto_spend_or_prior_owner_window(fresh,monkeypatch):
    db, team = fresh
    flags = _synthetic_funds(db,team,monkeypatch)
    shown = native_initial.workbench_view(db,team)
    assert flags["calls"] == [] and flags["owner"] == 0 and shown["bootstrap_status"]=="NO_GRANT"
    assert shown["status"]=="INITIAL_BOOTSTRAP_READY" and "Private fixture content" not in str(shown)
    receipt = native_initial.workbench_act(db,team,digest=shown["digest"],consent_sha="fixture",
                                    on_verified=lambda:pytest.fail("no implicit owner window unlock"))
    assert flags["owner"]==flags["confirmed"]==flags["consumed"]==1 and flags["calls"]==list(range(4))
    assert receipt["owner_bootstrap_digest"]==shown["digest"]
    assert db.get("planning_cases",team.pid)["stage"]=="BASELINE" and db.list("tasks","project_id",team.pid)==[]


def test_unknown_paid_start_stops_before_next_or_repeat(fresh,monkeypatch):
    db,team=fresh
    flags=_synthetic_funds(db,team,monkeypatch,hold=True)
    digest=native_initial.workbench_view(db,team)["digest"]
    with pytest.raises(HTTPException):native_initial.workbench_act(db,team,digest=digest,consent_sha="fixture")
    assert native_initial.workbench_view(db,team)["status"]=="BLOCKED"
    with pytest.raises(HTTPException):native_initial.workbench_act(db,team,digest=digest,consent_sha="fixture")
    assert flags["calls"]==[0] and flags["owner"]==1 and flags["consumed"]==0
    assert db.get("planning_cases",team.pid)["stage"]=="SCOPING"


def test_prior_approval_must_cover_exact_intent_even_after_all_probes(fresh,monkeypatch):
    db,team=fresh
    flags=_synthetic_funds(db,team,monkeypatch,change_intent=True)
    digest=native_initial.workbench_view(db,team)["digest"]
    with pytest.raises(HTTPException):native_initial.workbench_act(db,team,digest=digest,consent_sha="fixture")
    assert flags["calls"]==list(range(4)) and flags["consumed"]==0
    assert db.get("planning_cases",team.pid)["stage"]=="SCOPING"

@pytest.mark.parametrize("change", ["wrong_intent","foreign_build","foreign_instance","lookalike_provider",
                                     "duplicate_role","not_matched","disconnected","expired","stale_scope",
                                     "changed_registration","old_binding","brief_changed","sid_changed"])
def test_owner_approved_proposal_must_still_match_actual_source(fresh, monkeypatch, change):
    db, team = fresh
    flags = _synthetic_funds(db, team, monkeypatch)
    digest = native_initial.proposed_intent(db, team)["digest"]
    flags.update(approved=True, owner=1, intent=digest, index=[True]*len(team.actors))
    if change == "wrong_intent": digest = "0" * 64
    if change == "foreign_build": team.build = "other-build"
    if change == "foreign_instance": team.instance = "other-instance"
    if change == "lookalike_provider": team.seat_verifier = FixtureDriver()
    if change == "duplicate_role": team.actors[-1] = team.actors[1]
    if change == "not_matched": team.match = False
    if change == "disconnected": team.online = False
    if change in {"expired", "brief_changed"}:
        b = json.loads(team.initial_brief_json)
        if change == "expired": b["search_until"] = (now()-timedelta(seconds=3)).isoformat()
        else: b["quality"] = "Different owner criteria"
        team.initial_brief_json = json.dumps(b)
    if change == "stale_scope":
        revise(db, team.pid, db.get("planning_cases",team.pid)["version"], "different scope")
    if change == "changed_registration":
        p = db.get("projects",team.pid)
        p["metadata"]["engineering"]["request"]["key"] = "other"
        db.put("projects",p)
    if change == "old_binding":
        s = db.get("planning_cases",team.pid)
        s["engineering"]["succession"] = {"digest":"existing"}
        db.put("planning_cases",s)
    if change == "sid_changed":
        old = team.bootstrap_manifest
        def changed():
            m=old();m["roles"][2]["sid"]="different-host-session";return m
        team.bootstrap_manifest=changed
    with pytest.raises(HTTPException):
        native_initial.activate_bootstrap(db,team,intent_digest=digest)
    assert db.get("planning_cases",team.pid)["authorization"] is None and flags["consumed"]==0
    assert not db.list("tasks","project_id",team.pid)


def test_owner_cancels_no_model_no_planning(fresh,monkeypatch):
    from services import control_plane
    db,team=fresh
    flags=_synthetic_funds(db,team,monkeypatch)
    def cancel(*args,**kwargs): raise HTTPException(403,"cancelled")
    monkeypatch.setattr(control_plane.native_bootstrap_meter,"approve",cancel)
    digest=native_initial.workbench_view(db,team)["digest"]
    with pytest.raises(HTTPException):
        native_initial.workbench_act(db,team,digest=digest,consent_sha="test-pin")
    assert not flags["calls"] and not flags["consumed"] and db.get("planning_cases",team.pid)["stage"]=="SCOPING"
