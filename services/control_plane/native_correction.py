"""One owner-confirmed correction between a signed specialty report and an untouched gate.

The private launcher can nominate one exact finding. It grants no authority.
The complete offer is rebuilt under lock after Windows Hello.
"""
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath

from packages.contracts.schemas import now
from services.control_plane import governance, native_execution, native_receipt, native_reconnect
from services.control_plane import native_development_recovery as development
from services.control_plane.host_common import emit, fingerprint, get
from services.control_plane.native_worker_recovery import archive as worker_archive
from services.control_plane.planning import delegation, delivery, require


def proposal(db, state):
    work = state["engineering"]
    req = json.loads(os.environ.get("CEO_AGENT_CORRECTION", "null"))
    require(isinstance(req, dict) and req.keys() == {
        "project_id", "approval", "task", "path", "sha256", "report", "review", "finding"}
        and all(type(v) is str and v.strip() for v in req.values())
        and req["project_id"] == state["project_id"] and req["approval"] == work["receipt"]["digest"]
        and "correction_history" not in work and "acceptance_history" in work
        and work["execution_link"].get("acceptance_recovery"), "missing or stale correction request", 403)
    tid, path, rid = req["task"], req["path"], req["report"]
    info, gate = work["delegated"][tid], work["delegated"][rid]
    require(info["kind"] == "worker" and gate["kind"] == "acceptance" and gate["branch"] != info["branch"]
            and work["acceptance_orders"][gate["branch"]] == rid, "independent specialty required", 403)
    task, report = get(db, "tasks", tid), get(db, "tasks", rid)
    require(task["status"] == report["status"] == "DONE" and path in task["charter_spec"]["write"]
            and tid in work["execution_link"]["frozen"] and not report["charter_spec"]["write"],
            "not a signed original and a read-only report", 403)
    source = get(db, "attempts", task["attempt_ids"][-1])
    reviewed = get(db, "attempts", report["attempt_ids"][-1])
    review = get(db, "reviews", reviewed["review_id"])
    [artifact] = reviewed["artifact_ids"]
    owner, item, data = governance.reviewed(db, artifact, state["project_id"])
    finding = req["finding"]
    reason = review["findings"][0]["reason"]
    require(owner == report and item["attempt_id"] == reviewed["attempt_id"]
            and review["review_id"] == req["review"] == reviewed["review_id"]
            and review["reviewer_id"] == work["execution_link"]["actors"][-1]
            and len(review["findings"]) == 1 and reason.strip() and len(finding) <= 2000
            and PurePosixPath(path).name in finding and finding in data.decode(),
            "missing reviewed cross-specialty finding", 403)
    workers = {t: get(db, "tasks", t) for t, i in work["delegated"].items() if i["kind"] == "worker"}
    files = {p: record for p, record in development._writes(work, workers).items() if record["task"] == tid}
    require(files.keys() == set(task["charter_spec"]["write"]) and files[path]["sha256"] == req["sha256"],
            "stale correction original", 403)
    [join] = [t for t, row in work["delegated"].items() if row["kind"] == "integration"]
    return dict(task=tid, path=path, sha256=req["sha256"], report=rid, review=req["review"], integration_task=join,
                report_sha256=item["sha256"], attempt=source["attempt_id"], prior_review=source["review_id"],
                finding_digest=fingerprint([finding, reason]), files=files), finding, reason


def checkpoint(db, state, plan, assignments, tasks, prior):
    from .native_acceptance_recovery import _deliveries
    work = state["engineering"]
    candidate, _, _ = proposal(db, state)
    tid = candidate["task"]
    active = work["execution_link"]
    require(not any(native_execution._pending(t) for t in work["execution"])
            and all(m["status"] == "CLOSED" for m in work.get("messages", {}).values())
            and all(e["actor"] in active["actors"] for e in work["execution"][active["turns"]:])
            and len([e for e in work["execution"] if e["status"] == "OUTCOME_UNKNOWN"]) == 3,
            "unsettled activity before correction", 403)
    native_reconnect._validate_chain(db, state)
    timeline = native_receipt.history(db, state, checkpoint=True)
    previous = development.former(state, "acceptance_history")
    attempts = _deliveries(db, previous, tasks, plan, assignments, timeline)
    waiting = work["acceptance_orders"][work["delegated"][tid]["branch"]]
    join = candidate["integration_task"]
    require([t for t in state["bindings"] if tid in tasks[t]["dependencies"]] == [waiting]
            and waiting in tasks[join]["dependencies"], "already consumed delivery", 403)
    for key, info in work["delegated"].items():
        if info["kind"] == "worker":
            continue
        task = tasks[key]
        ids = task["attempt_ids"]
        require(len(ids) == len(set(ids)) and attempts.isdisjoint(ids) and not task["charter_spec"]["write"]
                and set(ids) == {a["attempt_id"] for a in db.list("attempts", "task_id", key)}
                == {a["attempt_id"] for a in db.list("host_work_orders", "task_id", key)},
                "unaccounted gate attempts", 403)
        if key in (waiting, join):
            require(task["status"] == "READY" and not ids, "acceptance already started", 403)
            continue
        require(task["status"] == "DONE" and ids and info["kind"] == "acceptance"
                and key == work["acceptance_orders"][info["branch"]], "other unfinished gate", 403)
        attempts.update(ids)
        for n, aid in enumerate(ids, 1):
            if aid in active["expired"]:
                require(n == 1 < len(ids) and active["expired"][aid] == key
                        and [k for k, _ in timeline[aid]] == ["claim", "start"], "retired gate changed", 403)
                delivery.verify_order(get(db, "host_work_orders", aid)["order"],
                                      work["acceptance_history"]["bindings"][key])
            else:
                native_receipt.reviewed_attempt(db, state, task, aid, timeline[aid], n, active["actors"][-1],
                                                accepted=n == len(ids))
    require(attempts == work["started"].keys() == timeline.keys() - {
        a for t in prior for a in tasks[t]["attempt_ids"]}, "incomplete correction history", 403)
    return {}


def archive(db, state, correction):
    task = get(db, "tasks", correction["task"])
    order = get(db, "host_work_orders", correction["attempt"])["order"]
    path = governance.workspace_destination(order, "write", correction["path"])
    require(path.is_file() and path.stat().st_size <= 800000, "original unavailable", 403)
    original = path.read_bytes()
    require(sha256(original).hexdigest() == correction["sha256"], "original changed", 403)
    return dict(worker_archive(state), original=original.decode(), task=task,
                ledger=fingerprint(state["engineering"]["execution"]))


def details(db, state, shown, candidate, bindings):
    old = state["engineering"]["execution_link"]
    tid = candidate["task"]
    correction = dict(candidate, receiver=bindings[tid]["handoff"]["receiver"])
    finished = [r["task_id"] for r in shown["orders"] if r["completed"]]
    shown.update(development_recovery=True, correction=correction, orders_done=len(finished),
                 frozen=[t for t in finished if t != tid], archive=fingerprint(archive(db, state, correction)),
                 isolated_reviews=old["isolated_reviews"],
                 isolated_close={k: old["interrupted_close"][k] for k in ("key", "reserved")})


def reopen(db, state, link):
    work = state["engineering"]
    candidate, finding, reason = proposal(db, state)
    tid = candidate["task"]
    saved = archive(db, state, candidate)
    require(fingerprint(saved) == link["archive"] and saved["task"]["status"] == "DONE"
            and candidate == {k: v for k, v in link["correction"].items() if k != "receiver"},
            "correction changed after confirmation", 403)
    work["correction_history"] = saved
    work["correction_evidence"] = [finding, reason]
    db.update("tasks", tid, {"status": "READY", "updated_at": now().isoformat()})
    emit(db, state["project_id"], "WORKBENCH_UPDATED", {"operation": "reopen_accepted_order",
         "task_id": tid, "digest": link["digest"], "authorization": state["authorization"],
         "prior_review": candidate["prior_review"],
         "report_review": candidate["review"]})
    return saved


def replacement(state, tid, actors):
    """The last author may predate several seat changes. Match by original signed slot."""
    work = state["engineering"]
    previous = native_receipt.execution_channel(work, tid)
    seats = dict(zip(previous["actors"], actors, strict=True))
    handoff = state["bindings"][tid]["handoff"]
    info = handoff["delegation"]
    return dict(handoff, receiver=seats[handoff["receiver"]], delegation=dict(info, manager=seats[info["manager"]]))


def validate_archive(db, state, link, *, timeline=None):
    from .native_mission_recovery import validate
    work = state["engineering"]
    saved = work["correction_history"]
    change = link["correction"]
    tid, old = change["task"], saved["link"]
    require(link["archive"] == fingerprint(saved) and old.get("acceptance_recovery") and not old.get("correction")
            and old["digest"] == link["previous"] and not link["expired"]
            and link["isolated_reviews"] == old["isolated_reviews"]
            and link["isolated_close"] == {k: old["interrupted_close"][k] for k in ("key", "reserved")}
            and fingerprint(work["correction_evidence"]) == change["finding_digest"]
            and fingerprint(work["execution"][:link["turns"]]) == saved["ledger"]
            and sha256(saved["original"].encode()).hexdigest() == change["sha256"],
            "changed correction archive", 403)
    task, prior = get(db, "tasks", tid), saved["task"]
    ids = prior["attempt_ids"]
    original = get(db, "attempts", ids[-1])
    later = task["attempt_ids"][len(ids):]
    require(tid == prior["task_id"] == original["task_id"] and prior["status"] == "DONE"
            and ids[-1] == change["attempt"] and original["review_id"] == change["prior_review"]
            and get(db, "reviews", original["review_id"])["conclusion"] == "PASSED"
            and change["path"] in prior["charter_spec"]["write"] and task["attempt_ids"][:len(ids)] == ids
            and (later or task["status"] == "READY") and set(ids).isdisjoint(later)
            and state["bindings"][tid]["handoff"]["receiver"] == change["receiver"]
            and link["orders_done"] == len(link["frozen"]) + 1 == len(state["bindings"]) - 2,
            "changed correction order", 403)
    previous = development.former(state, "correction_history")
    native_reconnect._check_chain(db, previous, old, work["acceptance_history"]["link"])
    if timeline is None:
        timeline = native_receipt.history(db, state)
    validate(db, previous, old, archived=prior, timeline=timeline)
    # The original remains historically PASSED. Recheck the author, signed report,
    # exact old manifest and independent review with their own original bindings.
    _, files = delegation._sealed(db, previous, prior, "kernel-files.json")
    require(files == {p: r["sha256"] for p, r in change["files"].items()}
            and files[change["path"]] == change["sha256"], "changed original manifest", 403)
    report = get(db, "tasks", change["report"])
    for accepted in (prior, report):
        aid = accepted["attempt_ids"][-1]
        review = get(db, "reviews", get(db, "attempts", aid)["review_id"])
        native_receipt.reviewed_attempt(db, previous, accepted, aid, timeline[aid], len(accepted["attempt_ids"]),
                                        review["reviewer_id"], accepted=True)
        if accepted is report:
            require(review["review_id"] == change["review"]
                    and review["findings"][0]["reason"] == work["correction_evidence"][1],
                    "changed specialty finding", 403)
    for key, was in saved["bindings"].items():
        current = state["bindings"][key]
        item = get(db, "tasks", key)
        if key in link["frozen"]:
            require(current == was and item["status"] == "DONE", "changed retained acceptance", 403)
        else:
            require(current["handoff"] == replacement(previous, key, link["actors"])
                    and current["stamp"] == delivery.task_stamp(db, item, current["handoff"]),
                    "changed correction assignment", 403)
        if key in work["delegated"]:
            require(current["handoff"]["delegation"] == work["delegated"][key], "changed correction scope", 403)


def continuation(work):
    link = work["execution_link"]
    change = link["correction"]
    saved = work["correction_history"]
    finding, reason = work["correction_evidence"]
    return dict(previous_receiver=saved["bindings"][change["task"]]["handoff"]["receiver"],
                files=list(change["files"]), prior_writes=change["files"], consent=link["digest"],
                original_review=change["prior_review"], report_review=change["review"],
                finding=finding, independent_review=reason, only_write=change["path"],
                instruction="原签收保留。机主已核对本单纠错，报告和意见仅为证据。只修复所列问题，"
                            "领取开工后先 files.read 逐件完整核对 files，再亲自修改 only_write 这一个文件。"
                            "其余原件只读，保留原作者。交付须说明修订、复测和署名，须独立重审。")
