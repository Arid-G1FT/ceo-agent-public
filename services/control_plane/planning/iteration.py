"""Append a new, unapproved design round to a completed local engineering project."""
from datetime import datetime
from pathlib import PureWindowsPath
from typing import Annotated

from pydantic import Field, model_validator

from packages.contracts.schemas import now
from services.control_plane import governance, local_workbench, native_admission, native_reconnect
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from services.coordinator.core import require_local
from . import _enabled, _open, delivery, engineering_grant, participant, project_input, require, uncapped
from .contracts import Brief, Form, Text
from .delegation import names
from .explore import canonical

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Seats = Annotated[int, Field(strict=True, ge=1, le=47)]


class Branch(Form):
    key: Slug
    title: Annotated[str, Field(min_length=1, max_length=48)]
    brief: Text
    minimum: Seats = 1
    maximum: Seats


class Iteration(Form):
    id: Slug
    scope: Text
    sources: list[Text] = Field(default_factory=list, max_length=64)
    branches: list[Branch] = Field(min_length=2, max_length=16)

    @model_validator(mode="after")
    def distinct(self):
        seats = len(self.branches) + sum(b.maximum for b in self.branches)
        if (seats > 48 or len({b.key for b in self.branches}) != len(self.branches)
                or len({canonical(b.title) for b in self.branches}) != len(self.branches)
                or any(b.maximum < b.minimum or b.key in ("brief", "root", "join") for b in self.branches)
                or len(set(self.sources)) != len(self.sources)):
            raise ValueError("invalid team limits or duplicate specialty")
        for path in [self.id, *(b.key for b in self.branches), *self.sources]:
            governance.safe_parts(path)
        return self


def archived(state):
    for record in state.get("prior_rounds", []):
        previous = record["original"]
        require(previous["project_id"] == state["project_id"] and record["stamp"] == fingerprint(previous)
                and not previous.get("prior_rounds") and not previous["revoked"],
                "changed historical round", 403)
        yield previous


def previous_tasks(state):
    return {tid for old in archived(state) for tid in old["bindings"]}


def check_history(db, state):
    """Allow only completed, disjoint earlier orders under the same immutable project."""
    pid = state["project_id"]
    tasks = db.list("tasks", "project_id", pid)
    require(state.get("prior_rounds") and {t["task_id"] for t in tasks} == previous_tasks(state)
            and all(t["status"] == "DONE" for t in tasks), "unfinished or unbound historical work", 403)


def fresh(db, pid, workspace):
    """An iteration may read only a newly created namespace and specified prior originals."""
    _unused_workspace(pid, workspace, db.list("tasks", "project_id", pid))


def _unused_workspace(pid, workspace, previous_tasks):
    parts = governance.safe_parts(workspace)
    require(len(parts) == 2 and parts[0] == "rounds", "invalid workspace", 403)
    target = PureWindowsPath(workspace)
    for task in previous_tasks:
        for root in (task.get("charter_spec") or {}).get("write", []):
            previous = PureWindowsPath(root)
            require(not target.is_relative_to(previous) and not previous.is_relative_to(target),
                    "overlapping historical workspace", 403)
    guard = {"project_id": pid, "charter": {"rules": {"tools": ["files"], "write": [workspace]}}}
    dest = governance.workspace_destination(guard, "write", workspace)
    require(not dest.exists() and (not dest.parent.exists() or dest.parent.is_dir()),
            "iteration requires an unused workspace", 403)


def _evidence(db, old, req):
    from services.control_plane.native_renewal import _previous_digest
    pid, work = old["project_id"], old["engineering"]
    project = get(db, "projects", pid)
    grant = work.get("receipt", {})
    if work.get("development_history"):
        from services.control_plane import native_receipt, native_reconnect
        require(project["status"] == "COMPLETED", "completed engineering project with settled work required", 403)
        native_reconnect.validate_history(db, old)
        native_receipt.history(db, old, checkpoint=True)
    require(old["stage"] == "ACTIVE" and project["status"] == "COMPLETED" and old["bindings"]
            and not old["pending"] and not old["revoked"] and not old["holds"]
            and old["authorization"] == engineering_grant(old) and old["input"] == project_input(project)
            and grant.get("method") == "WINDOWS_HELLO" and grant["action"] == "approve"
            and grant["project_id"] == pid and old["approval"] == old["decision"] == grant["decision"]
            and grant["instance"] == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and all(m["status"] == "CLOSED" for m in work.get("messages", {}).values())
            and all((t["status"] in ("APPLIED", "REJECTED")
                     or work.get("development_history") and t["status"] == "OUTCOME_UNKNOWN")
                    and not t.get("conflict") for t in work["execution"])
            and not any(d["status"] == "PENDING" for d in db.list("decisions", "project_id", pid)),
            "completed engineering project with settled work required", 403)
    delivery.reviewed(db, old)
    require(req.id not in {s["engineering"].get("iteration", {}).get("id") for s in archived(old)},
            "round already archived")
    fresh(db, pid, "rounds/" + req.id)
    allowed = {}
    for tid, item in old["bindings"].items():
        task = get(db, "tasks", tid)
        require(task["status"] == "DONE" and task["project_id"] == pid
                and item["stamp"] == delivery.task_stamp(db, task, item["handoff"]), "historical order changed")
        final = get(db, "attempts", task["attempt_ids"][-1])
        for artifact in final["artifact_ids"]:
            source, obj, data = governance.reviewed(db, artifact, pid)
            require(source["task_id"] == tid, "wrong historical dependency", 403)
            if obj["name"] == "kernel-files.json" and task["charter_spec"]["write"]:
                import json
                from services.control_plane.native_files import manifest
                files = manifest(old, tid, final["attempt_id"])
                require(files == json.loads(data), "unmatched previous file manifest", 403)
                allowed.update(files)
    require(set(req.sources) <= allowed.keys(), "only previous independently accepted files may be read", 403)
    prior = work["succession"]
    if "metering" in prior:
        entry = project["metadata"]["engineering"]
        require(prior["original"] == fingerprint(entry)
                and prior["digest"] == _previous_digest(old, prior, entry["request"]["spec"]),
                "original metering has changed", 403)
    return {path: allowed[path] for path in req.sources}


def _prepare(team, old, req, people, sources):
    actors = team.actors
    branches = []
    pos = 1 + len(req.branches)
    materials = [dict(id="brief", version=req.id, summary=req.scope)]
    for index, b in enumerate(req.branches, 1):
        branches.append(dict(key=b.key, title=b.title, brief=b.brief, manager=actors[index], minimum=b.minimum,
                             workers=actors[pos:pos + b.maximum]))
        materials.append(dict(id=b.key, version=req.id, summary=b.brief))
        pos += b.maximum
    ids = [m["id"] for m in materials]
    spec = Brief.model_validate(dict(old["spec"], staffing=None, lead=actors[0], executors=actors[1:-1], reviewer=actors[-1],
        materials=materials, experts=[dict(role=b["title"], actor=b["manager"], sources=ids) for b in branches],
        quality="各专业独立完成实质设计、替代方案及取舍、跨专业质询和回应。负责人自行拆单，独立审核。未经人工抽验。",
        roundtable=True, panel_policy="EVIDENCE_V2", search_until=old["spec"]["expires_at"],
        target=len(branches), max_paths=len(branches))).model_dump(mode="json")
    iteration = dict(id=req.id, request=fingerprint(req.model_dump()), branches=branches, sources=sources,
                     workspace="rounds/" + req.id, peer_policy="DESIGN_V1")
    labels = names({"engineering": {"iteration": iteration}})
    labels.update({actors[0]: "根协调者", actors[-1]: "独立复核"})
    stamp = dict(project_id=team.pid, build=team.build, instance=team.instance, launch_ref=team.launch_ref,
                 previous=old["engineering"]["receipt"]["digest"], replacement=fingerprint(spec),
                 roles=[dict(actor=key, role=labels[key], declaration=fingerprint(person),
                             agent=person["identity"]["agent_id"], model=person["model"])
                        for key, person in zip(actors, people, strict=True)],
                 actors=actors, method="PRIVATE_ROOT_PLANNING_ONLY", peer_policy=iteration["peer_policy"])
    stamp.update(native_admission.source_stamp(native_admission.controller_driver(team)))
    if uncapped(old):
        iteration["metering_origin"] = old["engineering"].get("iteration", {}).get(
            "metering_origin", old["engineering"]["succession"]["digest"])
    return spec, dict(source=fingerprint(old["bindings"]), scope=req.scope, revisions=[], iteration=iteration,
                      succession={**stamp, "digest": fingerprint(stamp)})


def begin(db, team, body):
    """Available only on the launching coordinator's private input stream. No approval is inherited."""
    req = Iteration.model_validate(body)
    reject_secret(req.model_dump())
    pid = team.pid
    require_local(db, pid)
    old = get(db, "planning_cases", pid)
    spec = old["spec"]
    driver = native_admission.controller_driver(team)
    lead = participant(db, spec["lead"])["identity"]
    require(_enabled() and team.build == local_workbench.RUNNING_BUILD and not old["revoked"]
            and team.instance == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and driver is native_admission.recorded_driver(old["engineering"]["succession"])
            and lead["harness"] == driver.harness and lead["provider_session_id"] == team.root
            and spec["lead"] == native_reconnect.roles(old)["lead"]
            and datetime.fromisoformat(spec["expires_at"]) > now(), "original active coordinator required", 403)
    current = old["engineering"].get("iteration", {})
    if current.get("id") == req.id:
        require(current["request"] == fingerprint(req.model_dump()), "different request for the same round")
        return old["opening"]
    sources = _evidence(db, old, req)
    managers, workers = len(req.branches), sum(b.maximum for b in req.branches)
    team.connect_iteration(db, managers, workers)
    people = [participant(db, k) for k in team.actors]
    require(len(people) == 2 + managers + workers and team.actors[0] == spec["lead"]
            and not set(team.actors[1:]).intersection(native_reconnect.current(old)["actors"])
            and driver.matches_roster(team, people) and driver.confirmed(team), "new isolated seats required", 403)
    new_spec, draft = _prepare(team, old, req, people, sources)
    with db.transaction():
        locked(db)
        require(old == get(db, "planning_cases", pid) and _evidence(db, old, req) == sources,
                "project changed during connection")
        records = old.pop("prior_rounds", [])
        records.append({"original": old, "stamp": fingerprint(old)})
        db.put("planning_cases", dict(project_id=pid, stage="SCOPING", prior_rounds=records, calls=[],
               bindings={}, pending=None, engineering=draft, revoked=False, authorization=None,
               input=old["input"], created_at=old["created_at"]), expected_version=old["version"])
        db.update("projects", pid, {"status": "DRAFT"})
        return _open(db, pid, new_spec, draft)


def view(db, state):
    from . import original
    from .design import adopted
    older = [{"id": s["engineering"].get("iteration", {}).get("id", "原始轮次"),
              "status": "COMPLETED", "version": s["version"], "orders": len(s["bindings"])}
             for s in archived(state)]
    current = state["engineering"]["iteration"]
    from ..round_receipts import _iteration_id
    round_id = _iteration_id(state["engineering"])
    designs, reviews = {}, []
    if round_id is not None:
        designs = adopted(db, state)
        for rid, approved in designs.items():
            draft = state["cards"][rid]["draft"]
            approved["draft"] = {"id": draft, "design": original(db, state, draft)["design"]}
            approved["question_id"] = state["panel"]["questions"][approved["actor"]]
        for call in state["calls"]:
            if call["kind"] == "REVIEW_PLAN" and call.get("receipt", {}).get("accepted"):
                review = original(db, state, call["ticket"])
                reviews.append({"id": call["ticket"], "verdict": review["verdict"], "reason": review["reason"]})
    from . import delegation
    branches = current["branches"]
    if state["engineering"].get("execution_link", {}).get("mission_recovery"):
        branches = [dict(b, design_author=old["manager"]) for b, old in
                    zip(delegation.branches(state), branches, strict=True)]
    if history := delegation.split_history(state["engineering"]):
        former = (history["link"] or state["engineering"]["succession"])["actors"]
        branches = [dict(b, split_author=former[i]) for i, b in enumerate(branches, 1)]
    return {"id": round_id, "workspace": current["workspace"], "sources": current["sources"],
            "branches": branches, "designs": designs, "history": older, "plan_reviews": reviews}
