"""Registration and versioned scoping only. Neither operation grants execution."""
from services.control_plane.native_admission import original_binding

from contextlib import closing
import json
from pathlib import Path
import sqlite3

from fastapi import HTTPException
from pydantic import TypeAdapter

from packages.contracts.schemas import Goal, Project
from packages.contracts.v2 import CapabilityDeclaration
from services.control_plane.host_common import emit, fingerprint, get, locked, reject_secret
from services.coordinator.core import require_local
from . import NOTICE, case_for, project_input, require
from .contracts import Brief, Form, Key, Text


class Intake(Form):
    key: Key
    goal: Text


def _draft(db, project, source=None):
    pid = project["project_id"]
    state = db.insert("planning_cases", {
        "project_id": pid, "stage": "SCOPING", "authorization": None, "revoked": False,
        "engineering": {"source": source, "scope": "", "revisions": []},
        "input": project_input(project), "calls": [], "bindings": {}, "pending": None, "notice": NOTICE})
    emit(db, pid, "WORKBENCH_UPDATED", {"stage": "SCOPING", "version": state["version"]})
    return status(state)


def status(state):
    result = {k: state[k] for k in ("project_id", "stage", "version", "revoked", "notice")}
    result["scope"] = state["engineering"]["scope"]
    if selection := state["engineering"].get("staffing_selection"):
        result["staffing_selection"] = selection
    return result


def register(db, *, key, goal):
    request = Intake(key=key, goal=goal).model_dump()
    reject_secret(request)
    with db.transaction():
        locked(db)
        old = db.list("projects", "metadata.engineering.request.key", key)
        if old:
            require(len(old) == 1 and old[0]["metadata"]["engineering"]["request"] == request,
                    "registration key already used")
            return status(get(db, "planning_cases", old[0]["project_id"]))
        project = db.insert("projects", Project(
            title=request["goal"].splitlines()[0][:100], goal=request["goal"],
            metadata={"execution_mode": "host", "engineering": {"request": request}}))
        pid = project["project_id"]
        db.insert("goals", Goal(project_id=pid, description=request["goal"]))
        emit(db, pid, "ENGINEERING_REGISTERED", {"request": fingerprint(request)})
        return _draft(db, project)


def revise(db, pid, version, scope):
    scope = TypeAdapter(Text).validate_python(scope.strip())
    reject_secret(scope)
    with db.transaction():
        locked(db)
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        require(state["stage"] == "SCOPING" and state["version"] == version and not state["revoked"]
                and get(db, "projects", pid)["status"] == "DRAFT", "refresh the current scope")
        work = state["engineering"]
        if work["scope"] != scope:
            work["revisions"].append({"version": version, "scope": work["scope"]})
            work["scope"] = scope
            state = db.put("planning_cases", state, expected_version=version)
            emit(db, pid, "WORKBENCH_UPDATED", {"stage": "SCOPING", "version": state["version"]})
        return status(state)


def _registration(path, pid):
    from services.control_plane.system_ops import snapshot_records, verify_references
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as source:
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        rows = snapshot_records(source)
        verify_references(rows)
        events = source.execute("SELECT event_id, project_id, data FROM events").fetchall()
    allowed = {"projects", "goals", "host_capabilities", "coordinator_sessions", "coordinator_commands",
               "coordinator_profiles", "coordinators"}
    require(all(not records or table in allowed for table, records in rows.items())
            and set(rows["projects"]) == {pid} and len(rows["goals"]) == len(events) == 1,
            "expected a single registration without execution or authority")
    project = rows["projects"][pid]
    goal = next(iter(rows["goals"].values()))
    require(goal["project_id"] == pid and goal["description"] == project["goal"]
            and goal["status"] == "PENDING", "invalid registration goal")
    entry = project["metadata"].get("engineering")
    require(entry and project["status"] == "DRAFT" and project["metadata"].keys() == {"execution_mode", "engineering"}
            and project["metadata"]["execution_mode"] == "host", "not an engineering registration")
    request = entry["request"]
    spec = Brief.model_validate(request["spec"])
    ids = [spec.lead, spec.reviewer, *spec.executors, *(e.actor for e in spec.experts)]
    people = {k: row["declaration"] for k, row in rows["host_capabilities"].items()}
    require(set(ids) == people.keys() and len(ids) == len(people)
            and entry["actors"] == fingerprint(people) and project["created_by"] == spec.lead
            and all(request[k] == v for k, v in project_input(project).items()), "registration integrity failure")
    sessions = set()
    for key, declaration in people.items():
        claim = CapabilityDeclaration.model_validate(declaration)
        require(key == fingerprint(declaration["identity"]) and claim.identity.harness == "codex"
                and claim.permission_coverage in ("PARTIAL", "NONE"), "invalid native declaration")
        sessions.add(claim.identity.provider_session_id)
    require(len(sessions) == len(ids) and all(row["provider_session_id"] in sessions and row["harness"] == "codex"
            for row in rows["coordinator_sessions"].values()), "unrelated sessions")
    require(all(row["event"]["type"] == "coordinator.session.mapped"
                and row["event"]["entity_id"] in rows["coordinator_sessions"]
                for row in rows["coordinator_commands"].values()), "unexpected command")
    event_id, project_id, data = events[0]
    event = json.loads(data)
    require(project_id == event["project_id"] == pid and event["event_id"] == event_id
            and event["event_type"] == "ENGINEERING_REGISTERED"
            and event["payload"] == {"root": spec.lead, "request": fingerprint(entry)},
            "registration event mismatch")
    return {name: rows[name] for name in sorted(allowed - {"coordinator_profiles", "coordinators"})}, event


def adopt(db, source, pid):
    """Offline, one-way registration import into a staged store. No attached writable source."""
    path = Path(source)
    require(db.backend == "sqlite" and not path.samefile(db.path), "distinct SQLite stores required")
    rows, event = _registration(path, pid)
    digest = fingerprint([rows, event])
    with db.transaction():
        locked(db)
        existing = case_for(db, pid)
        if existing:
            require(existing.get("engineering", {}).get("source") == digest, "project collision")
            return status(existing)
        entry = rows["projects"][pid]["metadata"]["engineering"]
        require(not db.list("projects", "metadata.engineering.request.key", entry["request"]["key"]),
                "registration key collision")
        for table, records in rows.items():
            for key, row in records.items():
                if table == "host_capabilities":
                    require(not db.list("settings", "setting_id", "verified-host:" + fingerprint(row["declaration"])),
                            "refuse inherited host authority")
                if db.list(table, db._key(table), key):
                    raise HTTPException(409, "record collision during adoption")
                db.insert(table, row)
        # Keep the immutable source event id and timestamp, allocate a destination-local cursor.
        with db.connect() as conn:
            conn.execute("INSERT INTO events(event_id, project_id, data) VALUES (?,?,?)",
                         (event["event_id"], pid, json.dumps(event)))
        return _draft(db, rows["projects"][pid], digest)

def begin(db, pid, actor, version, spec, *, private_team=None):
    """Bind existing materials for offline planning. No host task or execution grant."""
    from . import _open, participant
    config = Brief.model_validate(spec)
    with db.transaction():
        locked(db)
        require_local(db, pid)
        project = get(db, "projects", pid)
        state = get(db, "planning_cases", pid)
        draft = state.get("engineering")
        require(draft and draft["scope"] and not state["revoked"]
                and version == draft.get("scope_version", state["version"])
                and project_input(project) == state["input"], "missing, stale or revoked scope")
        request = project["metadata"]["engineering"]["request"]
        if draft["source"]:
            require(config == Brief.model_validate(request["spec"]), "registration cannot be reassigned", 403)
            if request.get("dot"):
                draft["dot"] = {"name": request["dot"], "request_ref": request["key"]}
        require(actor == config.lead and (len(config.executors) >= 2 or config.staffing is not None)
                and actor not in config.executors,
                "distinct coordinator, manager and worker required", 403)
        people = [actor, *config.executors, config.reviewer, *(e.actor for e in config.experts)]
        from ..native_admission import require_supported_roster
        if private_team is not None:
            require(private_team.pid == pid and private_team.actors == people, "wrong engineering project or roster", 403)
        require_supported_roster((participant(db, k) for k in people), team=private_team)
        draft["scope_version"] = version
        return _open(db, pid, config.model_dump(mode="json"), draft)


def validate_handoff(state, nodes, tasks, assignments):
    """Every worker depends on the independently accepted manager handoff."""
    if state["engineering"].get("iteration", {}).get("branches"):
        from . import delegation
        return delegation.handoff(state, nodes, tasks, assignments)
    from . import staffing
    if staffing.solo(state["spec"]):
        return staffing.validate_solo(state, nodes, tasks, assignments)
    roots = [n for n in nodes.values() if n.parent is None]
    leaders = [n for n in nodes.values() if n.profile == "project_manager"]
    require(len(roots) == len(leaders) == 1 and roots[0].profile == "router"
            and leaders[0].parent == roots[0].key, "invalid coordinator or manager")
    lead, *workers = state["spec"]["executors"]
    first = [k for k, t in tasks.items() if t.node == leaders[0].key]
    require(len(first) == 1 and not tasks[first[0]].dependencies
            and assignments[first[0]]["receiver"] == lead, "manager must deliver first")
    require({t.node for t in tasks.values()} == nodes.keys() - {roots[0].key}
            and {a["receiver"] for a in assignments.values()} == {lead, *workers}, "incomplete assignment")
    for key, task in tasks.items():
        node, rule = nodes[task.node], task.charter
        if key != first[0]:
            require(node.profile == "workflow_worker" and node.parent == leaders[0].key
                    and first[0] in task.dependencies and assignments[key]["receiver"] in workers,
                    "worker must depend on the manager")
        if rule.read or rule.write or "files" in rule.tools:
            from ..native_admission import charter_provider
            require(rule.harness == charter_provider(state) and "files" in rule.tools and (rule.read or rule.write)
                    and {"native_files", "native_tools", "native_network"} <= set(rule.require),
                    "scoped native file, tool and network controls required", 403)
    require(any(t.charter.write for k, t in tasks.items() if k != first[0]), "missing implementation")
    if state["engineering"].get("staffing_advice", {}).get("mode") == "parallel":
        staffing.check_independent_frontier(state, tasks, assignments)


def check_receipt(db, state, task):
    from services.control_plane import native_reconnect
    from services.control_plane.governance import proof_for
    from services.control_plane.local_workbench import INSTANCE, RUNNING_BUILD
    from . import delegation, participant
    receipt = state["engineering"].get("receipt")
    if state["engineering"].get("implementation_generation"):
        from ..native_implementation_generation import validate
        validate(db,state)
    current = native_reconnect.validate(db, state) if state["engineering"].get("execution_link") else receipt
    require(RUNNING_BUILD and current and current["build"] == RUNNING_BUILD, "wrong execution release", 403)
    require(receipt and receipt["decision"] == state["decision"]
            and receipt["instance"] == get(db, "settings", INSTANCE)["instance"]
            and receipt["project_id"] == task["project_id"]
            and receipt["scope"] == state["engineering"]["scope"], "approval superseded", 403)
    if state["engineering"].get("iteration", {}).get("branches"):
        from . import panel
        if receipt.get("test_digest") or panel.pending_tests(state):
            require(panel.signed_tests(state), "missing verified test observations", 403)
        delegation.verify(db, state, task)
    actor = state["bindings"][task["task_id"]]["handoff"]["receiver"]
    required = set(task["charter_spec"]["require"])
    if required:
        if state["engineering"].get("seat_links") or delegation.retained(state["engineering"], task["task_id"]):
            from services.control_plane.native_receipt import execution_channel
            current = execution_channel(state["engineering"], task["task_id"])
            if current is original_binding(state["engineering"]):
                current = receipt
        proof = proof_for(db, participant(db, actor))
        require(proof and current["proofs"].get(actor) == fingerprint(proof)
                and required <= proof["verified"].keys(), "control evidence expired or changed", 403)
