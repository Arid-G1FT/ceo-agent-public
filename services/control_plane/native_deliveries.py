"""Deliver reviewed dependency text to authorized gates without granting file tools."""
from services.control_plane import governance, native_files
from services.control_plane.host_common import fingerprint, get
from services.control_plane.planning import delegation, delivery, require

PAGE_CHARS = 32000


def _position(work, actor, tid, aid):
    pages = []
    for t in work["execution"]:
        if t["actor"] != actor:
            continue
        if t["attempt"] == aid and t["status"] == "APPLIED" and t.get("action") == "submit":
            break
        if t.get("compacted") or t.get("failure") == "CONTEXT_COMPACTED":
            pages.clear()
        elif (t["attempt"] == aid and t["status"] == "APPLIED" and t.get("action") == "delivery_next"):
            require(t["task"] == tid and t["result"].get("page") == len(pages) + 1
                    and t["reply"] == fingerprint({"action": "delivery_next"}), "invalid delivery sequence", 403)
            pages.append(t["result"]["digest"])
    return pages


def integration_checks(state, actor, tid, aid):
    work = state["engineering"]
    return [m for m in work.get("messages", {}).values()
            if m["task_id"] == tid and m["sender"] == actor and m["target"] == state["spec"]["lead"]
            and m["status"] == "CLOSED" and m["created_at"] >= work["started"][aid]]


def correction_for(state, tid):
    change = state["engineering"].get("execution_link", {}).get("correction", {})
    # Historical corrections were accepted without a named integration recipient.
    return change if change.get("integration_task") == tid else None


def due(state, actor, tid, aid):
    kind = delegation.assignment(state, tid).get("kind")
    return kind == "acceptance" or (kind == "integration" and bool(correction_for(state, tid))
                                    and bool(integration_checks(state, actor, tid, aid)))


def _corrected(db, state, actor, gate, aid):
    tid, work = gate["task_id"], state["engineering"]
    change = correction_for(state, tid)
    link = work.get("execution_link")
    current = get(db, "planning_cases", state["project_id"])
    require(change and current["engineering"].get("execution_link") == link
            and integration_checks(current, actor, tid, aid), "missing approved correction delivery", 403)
    target = change["task"]
    worker = delegation.assignment(current, target)
    require(worker["kind"] == "worker", "not a corrected worker delivery", 403)
    gid = work["acceptance_orders"][worker["branch"]]
    group = delegation.assignment(current, gid)
    accepted = get(db, "tasks", gid)
    require(gid in gate["dependencies"] and target in accepted["dependencies"]
            and accepted["project_id"] == state["project_id"] and accepted["status"] == "DONE"
            and group["kind"] == "acceptance" and group["branch"] == worker["branch"],
            "correction has not passed specialty acceptance", 403)
    delivery.authority(db, accepted, current["bindings"][gid]["handoff"]["receiver"])
    report = get(db, "attempts", accepted["attempt_ids"][-1])
    require(report["task_id"] == gid and report["artifact_ids"], "missing specialty report", 403)
    for item in report["artifact_ids"]:
        task, artifact, _ = governance.reviewed(db, item, state["project_id"])
        require(task == accepted and artifact["attempt_id"] == report["attempt_id"], "wrong specialty report", 403)
    return change, group, [link["digest"], gid, report["review_id"], change["path"]]


def page(db, state, actor, gate, aid):
    """Only Kernel-chosen, complete, independently signed manifests are eligible."""
    work = state["engineering"]
    tid = gate["task_id"]
    group = delegation.assignment(state, tid)
    require(group["kind"] in ("acceptance", "integration") and group["manager"] == actor
            and gate["attempt_ids"][-1] == aid and aid in work["started"]
            and gate["project_id"] == state["project_id"], "wrong acceptance channel", 403)
    delivery.authority(db, gate, actor)
    pages = _position(work, actor, tid, aid)
    offset, remaining = len(pages) * PAGE_CHARS, PAGE_CHARS
    originals, parts = [], []
    more = False
    change = None
    scope, dependencies = group, gate["dependencies"]
    if group["kind"] == "integration":
        change, scope, stamp = _corrected(db, state, actor, gate, aid)
        dependencies = [change["task"]]
        originals.append(stamp)
    else:
        require(work["acceptance_orders"][group["branch"]] == tid, "wrong acceptance order", 403)
    for dep in dependencies:
        task = get(db, "tasks", dep)
        info = delegation.assignment(state, dep)
        require(info["kind"] == "worker" and info["branch"] == scope["branch"]
                and info["parent_task"] == scope["parent_task"] and task["status"] == "DONE"
                and task["project_id"] == state["project_id"], "not an accepted group delivery", 403)
        delivery.authority(db, task, state["bindings"][dep]["handoff"]["receiver"])
        source = task["attempt_ids"][-1]
        artifact, files = delegation._sealed(db, state, task, "kernel-files.json")
        require(files == native_files.manifest(state, dep, source)
                and set(files) == set(task["charter_spec"]["write"]), "changed delivery manifest", 403)
        order = get(db, "host_work_orders", source)["order"]
        require(order["task_id"] == dep and order["project_id"] == state["project_id"]
                and order["attempt_id"] == source, "changed delivery order", 403)
        originals.append([dep, source, artifact, files])
        if change:
            path = change["path"]
            require(source != change["attempt"] and path in files and files[path] != change["sha256"],
                    "not the corrected version", 403)
            files = {path: files[path]}
        for name, digest in sorted(files.items()):
            text = native_files.verified_text(order, name, digest)
            size = max(1, len(text))
            if offset >= size:
                offset -= size
                continue
            if remaining:
                chunk = text[offset:offset + remaining]
                parts.append(dict(task_id=dep, manifest=artifact, path=name, offset=offset,
                                  text=chunk, sha256=digest))
                remaining -= max(1, len(chunk))
                more |= len(chunk) < len(text) - offset
            else:
                more = True
            offset = 0
    seal = fingerprint([state["project_id"], state["authorization"], actor, tid, aid, group, originals, PAGE_CHARS])
    require(parts and all(d == seal for d in pages), "changed or exhausted delivery pages", 403)
    return dict(page=len(pages) + 1, more=more, parts=parts, digest=seal)
