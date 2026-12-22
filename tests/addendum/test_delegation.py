"""Delegation contract regressions. Test data only, no host or real authority."""
from copy import deepcopy

from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from services.control_plane import governance, host, workbench_roles
from services.control_plane.planning import engineering


def children(*args):
    from services.control_plane.planning.delegation import children as prepare
    return prepare(*args)


def teams():
    lanes = []
    for key in ("cards", "web", "storage"):
        lanes.append(dict(key=key, title=key.title(), manager=key+"-lead", minimum=2,
                          workers=[key+"-one", key+"-two", key+"-three"], brief="produce "+key))
    iteration = dict(id="next", branches=lanes, workspace="rounds/next", sources={"site/base.js": "b"*64})
    spec = {"lead": "root", "reviewer": "reviewer", "experts": [],
            "executors": [l["manager"] for l in lanes] + [w for l in lanes for w in l["workers"]]}
    return {"engineering": {"iteration": iteration}, "spec": spec}


def split():
    return [{"slot": 2, "title": "examples", "mission": "develop example cards", "files": ["lessons/a.js"],
             "acceptance": "concrete worked examples"},
            {"slot": 1, "title": "outline", "mission": "assemble the full outline", "files": ["index.js"],
             "acceptance": "verify outline", "after": [2]}]


def manager_plan(state):
    plan = {"nodes": [], "tasks": []}
    assignment = {}
    for key in ("root", "cards", "web", "storage"):
        root = key == "root"
        plan["nodes"].append(dict(key=key, parent=None if root else "root",
                                  profile="router" if root else "project_manager",
                                  title=key, mission=key+" design", reason="specialty", permissions=["text","files"]))
        if not root:
            plan["tasks"].append(dict(key=key, node=key, title="Organize "+key, description="delegate "+key,
                                      charter={"harness":"codex", "tools":["text"]}))
            assignment[key] = dict(receiver=key+"-lead", continuing=True, directions=["design-"+key])
    return *host.validate_plan(host.PlanProposal.model_validate(plan)), assignment


def test_three_managers_receive_only_missions_before_approval():
    state = teams()
    nodes, tasks, assignments = manager_plan(state)
    engineering.validate_handoff(state, nodes, tasks, assignments)
    for change in ("substitute", "missing", "misroute", "prewrite", "depend"):
        ns, ts, a = deepcopy((nodes, tasks, assignments))
        if change == "substitute":
            a["cards"]["receiver"] = "cards-one"
        if change == "missing":
            del ts["cards"]
        if change == "misroute":
            ns["storage"].parent = "cards"
        if change == "prewrite":
            ts["cards"].charter.write = ["site"]
        if change == "depend":
            ts["cards"].dependencies = ["storage"]
        with pytest.raises(HTTPException):
            engineering.validate_handoff(state, ns, ts, a)


def test_lead_selects_real_seats_paths_and_dependencies():
    state = teams()
    assert workbench_roles.roster(state)["storage-lead"] != workbench_roles.roster(state)["cards-lead"]
    result = children(state, "cards-lead", split())
    assert [r["receiver"] for r in result] == ["cards-two", "cards-one"]
    assert result[1]["after"] == [2]
    rule = result[0]["charter"]
    assert rule["write"] == ["rounds/next/cards/lessons/a.js"]
    assert rule["network"] == "deny" and set(rule["require"]) == set(governance.NATIVE[:3])
    for denied in ("site/base.js", "rounds/next/web/lessons/a.js", "rounds/next/cards/index.js"):
        with pytest.raises(HTTPException):
            governance.allowed_path(rule, "write", denied)
    with pytest.raises(HTTPException):
        children(state, "root", split())


@pytest.mark.parametrize("change", [
    {"slot": 2}, {"slot": 4}, {"slot": True}, {"after": [1]}, {"after": [3]}, {"after": [2, 2]},
    {"network": "allow"}, {"receiver": "web-one"}, {"files": ["../web/x.js"]},
    {"files": ["LESSONS/A.js"]}, {"files": ["lessons/a.js/inner"]}, {"files": ["lessons"]},
    {"files": ["test./x"]}, {"files": ["NUL.js"]}, {"files": []}, {"files": [".git/config"]},
    {"files": ["a"*256]}, {"files": ["汉"*256]}, {"files": ["/".join(["a"*82]*6)]},
    {"files": ["/bad"]}, {"files": ["X:/bad"]}, {"files": ["README.md", "Readme.md"]},
])
def test_no_actor_injection_conflicting_paths_or_fake_dependencies(change):
    assignments = split()
    assignments[-1].update(change)
    with pytest.raises((HTTPException, ValidationError, ValueError)):
        children(teams(), "cards-lead", assignments)


def test_minimum_is_per_lane_not_global():
    with pytest.raises(HTTPException):
        children(teams(), "cards-lead", split()[:1])
    state = teams()
    state["engineering"]["iteration"]["branches"][0]["minimum"] = 1
    assert len(children(state, "cards-lead", split()[:1])) == 1
