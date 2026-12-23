"""Non-mutating control checks for a Windows operator's reviewed scope."""
from pathlib import PureWindowsPath
import re

from fastapi import HTTPException

from services.control_plane import governance
from services.control_plane.codex_session import isolation_report
from services.control_plane.host_common import fingerprint
from services.control_plane.planning import require


def baseline(state, plan, assignments, native):
    """Only compare strings here. Resolving even part of the path requires a live Worker claim."""
    if state["engineering"].get("iteration"):
        # Iterations may only read individual prior deliveries, never repeat the original bulk copy.
        return None
    materials = [m for m in state["spec"]["materials"] if m["id"] == "baseline"]
    path = native.baseline if native else None
    if not materials and not path:
        return None
    require(path and len(materials) == 1 and materials[0]["kind"] == "FACT", "missing source pin")
    source = PureWindowsPath(path)
    require(source.is_absolute() and re.fullmatch("[a-zA-Z]:", source.drive)
            and len(source.parts) >= 3 and source.as_posix() == path and ".." not in source.parts
            and re.findall(r"[a-zA-Z]:/[^。；，\r\n]+", materials[0]["summary"]) == [path],
            "source differs from the registered location")
    from .planning.staffing import solo
    worker = state["spec"]["executors"][0 if solo(state["spec"]) else 1]
    candidates = [t for t in plan.tasks if assignments[t.key]["receiver"] == worker and t.charter.write]
    require(len(candidates) == 1 and len(candidates[0].charter.write) == 1, "ambiguous copy destination")
    task = candidates[0]
    return {"source": path, "destination": task.charter.write[0], "task": task.key}


def gateway(charter):
    """Exercise the actual path and operation filter without accessing a project or creating files."""
    rules = charter.model_dump()
    require(rules["network"] == "deny" and "files" in rules["tools"]
            and set(rules["tools"]) <= {"files", "text"}, "unsupported tools")
    denied = []
    for action in ("read", "write"):
        for root in rules[action]:
            governance.allowed_path(rules, action, root + "/probe")
    root = (rules["read"] + rules["write"])[0]
    for action, path in (("read", "../outside"), ("read", root + "/../outside"),
                         ("write", root + "/.git/config"), ("write", "D:/outside")):
        try:
            governance.allowed_path(rules, action, path)
        except HTTPException as error:
            if error.status_code == 403:
                denied.append([action, path])
                continue
        raise HTTPException(403, "unexpected gateway access")
    return {"rules": rules, "denied": denied}


def report(state, actor, person, tasks, native):
    """Bind the private startup receipt and executed negative checks to this declaration and version."""
    from .planning.staffing import solo
    from . import native_admission
    link = state["engineering"]["succession"]
    workers = state["spec"]["executors"] if solo(state["spec"]) else state["spec"]["executors"][1:]
    require(native and native_admission.controller_driver(native) is native_admission.CODEX
            and person["identity"]["harness"] == native_admission.CODEX.harness,
            "no native file controls verifier for this engineering provider", 403)
    require(native.live() and native.pid == state["project_id"] and native.launch_ref == link.get("launch_ref")
            and native.instance == link["instance"] and native.build == link["build"]
            and actor in workers and actor in native.actors, "live worker required")
    sid = person["identity"]["provider_session_id"]
    client = native.client
    record = client.controls.get(sid)
    require(record and client.threads.get(sid) == person["model"] and record["thread"]["id"] == sid
            and record == isolation_report(record, {"model": person["model"], **record["request"]}, native.desktop.sha),
            "isolation handshake changed", 403)
    needed = {key for t in tasks for key in t.charter.require}
    require(needed == set(governance.NATIVE[:3]), "unsupported native protection")
    details = {"handshake": record, "launch_ref": native.launch_ref, "project": native.pid,
               "build": native.build, "instance": native.instance, "worker": fingerprint(person),
               "decision": state["decision"], "checks": {t.key: gateway(t.charter) for t in tasks}}
    evidence = {"native_files": [record["activePermissionProfile"], record["runtimeWorkspaceRoots"],
                                  record["request"]["config"]["permissions"], details["checks"]],
                "native_tools": [record["isolatedDynamicTools"], record["request"]["dynamicTools"], record["readback"]],
                "native_network": [record["sandbox"], record["request"]["config"]["web_search"]]}
    return {**details, "verified": {key: fingerprint([key, details, evidence[key]]) for key in sorted(needed)}}
