"""Only the verified Windows operator can bind a live, tested host to a reviewed plan."""
from uuid import uuid4
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from services.control_plane import governance, workbench_owner, planning
from services.control_plane.host_common import fingerprint
from tests.addendum.test_reviewed_dispatch import pilot, reviewed, verified, BUILD


def observed(sid=None):
    from tests.addendum.test_native_team import started
    response = started()
    key = response["thread"]["id"] = sid or response["thread"]["id"]
    response.update(activePermissionProfile={"id": "ceo_isolated", "extends": None}, runtimeWorkspaceRoots=[],
                    readback={"thread": key, "ephemeral": True, "cwd_verified": True, "servers": []})
    return response


def installed(p):
    from services.control_plane.codex_session import isolation_report, thread_request
    for name in ("lead", "developer", "worker", "judge"):
        identity = dict(harness="codex", agent_id=name, provider_session_id=str(uuid4()))
        p.ids[name] = p.lab.cap(name, identity=identity)["capability_id"]
    p.spec.update(lead=p.ids["lead"], reviewer=p.ids["judge"], executors=[p.ids["developer"], p.ids["worker"]])
    reviewed(p, False)
    state = p.db.get("planning_cases", p.pid)
    spec = state["spec"]
    roster = [spec["lead"], *spec["executors"], spec["reviewer"]]
    people = [planning.participant(p.db, a) for a in roster]
    ids = [person["identity"]["provider_session_id"] for person in people]
    launch = "one-launch"
    state["engineering"]["succession"] = {"project_id": p.pid, "instance": p.instance, "build": BUILD,
        "digest": fingerprint("signed"), "launch_ref": launch, "actors": roster,
        "replacement": fingerprint(planning.Brief.model_validate(spec).model_dump(mode="json")),
        "roles": [dict(actor=k, declaration=fingerprint(person)) for k, person in zip(roster, people)]}
    p.db.put("planning_cases", state, expected_version=state["version"])
    client = SimpleNamespace(threads={k: person["model"] for k, person in zip(ids[1:], people[1:])},
                             controls={}, confirmed=lambda: True, preflight_turn=lambda _: None)
    for sid, model in client.threads.items():
        response = observed(sid)
        response["model"] = model
        client.controls[sid] = isolation_report(response, thread_request("empty", model), "f" * 64)
    from services.control_plane.native_admission import CODEX
    return SimpleNamespace(seat_verifier=CODEX, pid=p.pid, actors=roster, launch_ref=launch, instance=p.instance, live=lambda: True,
                           root=ids[0], build=BUILD, client=client, baseline=None, desktop=SimpleNamespace(sha="f" * 64))


def preview(p, team):
    return workbench_owner.preview(p.db, p.pid, BUILD, p.instance, native=team)


def sign(p, team, view):
    action = workbench_owner.Action(action="approve", digest=view["digest"])
    return workbench_owner.decide(p.db, p.pid, BUILD, p.instance, action, native=team)


def test_live_controls_pending_until_scope_verification(pilot, monkeypatch):
    p = pilot
    team = installed(p)
    operator = []
    verified(monkeypatch, lambda *args: operator.append(True))
    shown = preview(p, team)
    worker = p.ids["worker"]
    cap = planning.participant(p.db, worker)
    assert not shown["blocked"] and not governance.proof_for(p.db, cap)
    assert set(shown["control_reports"][worker]["verified"]) == set(governance.NATIVE[:3])
    assert preview(p, team) == shown and not operator
    receipt = sign(p, team, shown)
    proof = governance.proof_for(p.db, cap)
    assert operator == [True] and receipt["proofs"][worker] == fingerprint(proof)
    assert proof["verified"] == shown["control_reports"][worker]["verified"]
    assert sign(p, team, shown) == receipt and operator == [True]
    assert len(p.db.list("tasks")) == 2
    governance.withdraw(p.db, worker)
    assert not governance.proof_for(p.db, cap)
    assert sign(p, team, shown) == receipt and not governance.proof_for(p.db, cap)


def test_changed_or_missing_real_session_control_blocks_before_and_during_verification(pilot, monkeypatch):
    p = pilot
    team = installed(p)
    view = preview(p, team)
    sid = planning.participant(p.db, p.ids["worker"])["identity"]["provider_session_id"]
    verified(monkeypatch, lambda *a: team.client.controls.pop(sid))
    with pytest.raises(HTTPException):
        sign(p, team, view)
    assert preview(p, team)["blocked"] and not p.db.list("tasks")
    assert not governance.proof_for(p.db, planning.participant(p.db, p.ids["worker"]))


def test_malformed_source_cannot_enter_approval(pilot):
    p = pilot
    team = installed(p)
    team.baseline = "D:/unlisted/project"
    assert preview(p, team)["blocked"]
    assert not p.db.list("tasks")

@pytest.mark.parametrize("case", ["profile", "roots", "mcp", "cursor", "readback", "read_access", "cwd"])
def test_independent_thread_readback_and_restricted_profile_required(case, tmp_path):
    from services.control_plane.codex_session import Client
    from tests.addendum.test_native_team import started
    client = Client.__new__(Client)
    client.desktop = SimpleNamespace(cwd=tmp_path, sha="e"*64)
    client.threads, client.controls = {}, {}
    response = {**started(), "activePermissionProfile":{"id":"ceo_isolated","extends":None},
                "runtimeWorkspaceRoots":[], "cwd": str(tmp_path)}
    sid = response["thread"]["id"]
    mcp = {"data":[],"nextCursor":None}
    readback = {"thread":{"id":sid,"ephemeral":True,"cwd":str(tmp_path)}}
    if case == "profile":
        response["activePermissionProfile"] = {"id":":read-only"}
    if case == "roots":
        response["runtimeWorkspaceRoots"] = ["other"]
    if case == "mcp":
        mcp["data"].append({"name":"files"})
    if case == "cursor":
        mcp["nextCursor"]="more"
    if case == "readback":
        readback["thread"]["id"]=str(uuid4())
    if case == "read_access":
        response["sandbox"]["readOnlyAccess"] = {"type":"fullAccess"}
    if case == "cwd":
        readback["thread"]["cwd"] = "other"
    client.rpc = lambda method, params: {"thread/start":response, "mcpServerStatus/list":mcp, "thread/read":readback}[method]
    with pytest.raises(HTTPException):
        client.seat("sol")
    assert not client.threads and not client.controls


def test_host_profile_denies_direct_reads_and_command_network():
    from services.control_plane.codex_session import thread_request
    request = thread_request("empty", "sol")
    assert request["runtimeWorkspaceRoots"] == []
    assert request["permissions"] == request["config"]["default_permissions"] == "ceo_isolated"
    assert request["config"]["permissions"]["ceo_isolated"] == {
        "filesystem":{":root":"deny"}, "network":{"enabled":False}}

def test_full_material_path_not_its_whitespace_prefix(pilot):
    p = pilot
    p.spec["materials"].append({"id":"baseline", "kind":"FACT", "version":"location-only",
                                "summary":"原始工程位置 D:/input/current source/课程 文件。仅此目录。"})
    team = installed(p)
    for prefix in ("D:/input/current", "D:/input/current source/课程"):
        team.baseline = prefix
        assert preview(p, team)["blocked"]
    team.baseline = "D:/input/current source/课程 文件"
    assert preview(p, team)["baseline"]["source"] == team.baseline


def test_unknown_native_capability_or_sandbox_drift_refuses_approval(pilot):
    team = installed(pilot)
    actor = pilot.ids["worker"]
    sid = planning.participant(pilot.db, actor)["identity"]["provider_session_id"]
    team.client.controls[sid]["sandbox"]["networkAccess"] = True
    assert preview(pilot, team)["blocked"]
    assert not pilot.db.list("tasks")


def test_malformed_native_response_does_not_create_evidence():
    from services.control_plane.codex_session import isolation_report, thread_request
    report = isolation_report(observed(), thread_request("empty", "sol"), "f" * 64)
    assert report["request"]["environments"] == report["request"]["dynamicTools"] == []
    with pytest.raises(HTTPException):
        isolation_report({**observed(), "isolatedDynamicTools": False}, thread_request("empty", "sol"), "f" * 64)
    with pytest.raises(HTTPException):
        isolation_report(observed(), {**thread_request("empty", "sol"), "environments": ["local"]}, "f" * 64)


def test_only_exact_scope_can_expose_read_only_baseline(pilot):
    p = pilot
    p.spec["materials"].append({"id": "baseline", "version": "location-only", "kind": "FACT",
                                "summary": "Location D:/input/current。Source of truth."})
    team = installed(p)
    assert preview(p, team)["blocked"]
    for path in ("D:/input", "D:/input/current/../current","C:/input/current", "D:/input/current/private"):
        team.baseline = path
        assert preview(p, team)["blocked"]
    team.baseline = "D:/input/current"
    report = preview(p, team)
    assert report["baseline"] == {"source": team.baseline, "destination": "site", "task": "step1"}
    assert not report["blocked"] and not p.db.list("tasks")


def test_control_evidence_cannot_replace_revoked_proof(pilot):
    from datetime import timedelta
    from packages.contracts.schemas import now
    p = pilot
    team = installed(p)
    actor = p.ids["worker"]
    governance.attest(p.db, actor, {"native_tools": "c" * 64}, now()+timedelta(minutes=5), BUILD)
    governance.withdraw(p.db, actor)
    assert preview(p, team)["blocked"]
    assert not p.db.list("tasks")
