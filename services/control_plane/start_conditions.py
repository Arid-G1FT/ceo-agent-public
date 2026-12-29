"""Evidence for an explicit L1 start condition is distinct from accepting a report."""
import re

from fastapi import HTTPException
from pydantic import Field

from packages.contracts.v2 import Contract, Text
from services.control_plane import governance
from services.control_plane.host_common import emit, fingerprint, get


class Confirmation(Contract):
    evidence_id: Text
    quote: Text = Field(max_length=2000)


class Recheck(Contract):
    task_id: Text
    attempt_id: Text
    review_id: Text
    message_id: Text
    content: Text = Field(max_length=4000)


def _title_pattern(title):
    name = re.escape(title)
    return rf"(?:{name}|《{name}》)"


def _start_action(task, orders):
    # "Start" without a named recipient is unambiguous only for one dependent job.
    action = rf"(?:开始)?(?:起草|拟写|写|编写|制作|准备|整理|撰写)?{_title_pattern(task.title)}"
    if len(task.dependencies) == 1 and sum(bool(t.dependencies) for t in orders.values()) == 1:
        return rf"(?:{action}|开工|开始(?:工作)?)"
    return action


def explicit_gate(rule, task, orders):
    """Require the user's timing relation, not just any sentence in both assignments."""
    text = rule.rstrip("。.!！；;").strip()
    # A cancelled wait can still have a perfectly grammatical "after ... then".
    # Validate the instruction as a whole, even if a positive phrase is quoted inside it.
    if re.search(r"不(?:用|必|须|需|要|等|再|是|应|得)|无[需须]|毋须|没(?:有)?必要|免于|别等|取消|撤销|撤回|示例|转述",
                 re.sub(r"\s+", "", text)):
        return False
    title = _title_pattern(task.title)
    action = _start_action(task, orders)
    # This validates the form of a condition only. It never establishes that
    # it holds. The independent reviewer still has to cite the complete proof.
    return bool(
        re.fullmatch(rf"[\w，、（） -]+(?:才(?:能|可(?:以)?)|后[， ]*再){action}", text)
        or re.fullmatch(rf"(?:开始|起草|编写|制作)?{title}(?:的)?(?:开工|开始)?(?:前提|条件)是[\w，、（） -]+", text)
        or re.fullmatch(rf"(?:start|begin)(?: writing)? {title} only (?:if|after|when) [\w ,()-]+", text, re.I)
    )


def _waives_wait(clause, title, action, *, immediate):
    """Keep a waiver local to the job it names, even if two jobs share a sentence."""
    parts = [part.strip() for part in re.split(r"[，,：:]", clause)]
    for index, part in enumerate(parts):
        # A correction can name the job after the waived check: 不用等核验，直接写说明。
        next_action = index + 1 < len(parts) and re.fullmatch(
            rf"(?:请)?(?:直接|马上|立即|现在|先)?{action}", parts[index + 1])
        topic = index > 0 and parts[index - 1] == title
        waiver = re.search(r"(?:不(?:用|必|需(?:要)?|要|再)|无[需须]|毋须|别)(?:再)?等", part)
        if waiver:
            # In "A 不用等 B", B is the object of the wait.
            subject = part[:waiver.start()].strip()
            if title in subject:
                return True
            if subject not in ("", "请", "更正") or title in part:
                continue
            standalone = (immediate and index + 1 == len(parts)
                          and all(prefix in ("更正", "改为") for prefix in parts[:index]))
            if topic or next_action or standalone:
                return True
        if not re.search(r"(?<![不勿别])(?<!不要)(?<!不得)(?:撤回|取消|撤销|作废)", part):
            continue
        named = topic or next_action or title in part
        reference = re.search(r"上(?:面这|一)句|前一句|这(?:一)?(?:句|条)(?:要求)?|这个条件|该条件", part)
        if reference and (immediate or named):
            return True
        wait = r"(?:等待|开工|前提|启动条件|先决条件|才可|才能)"
        if named and re.search(wait, part):
            return True
        if re.match(rf"请?(?:撤回|取消|撤销|作废)?(?:上面的|原来的|这个|这条)?{wait}", part):
            return True
    return False


def _withdrawn_wait(before, after, task, orders):
    """A verbatim prerequisite must still be an instruction in the original request."""
    lines = re.split(r"[。！？!?；;\n\r]+", before.strip(" \t.。！？!?；;\n\r"))
    if re.search(r"(?:示例|例句|例子|举例|例如|比如|转述|来信原文|旧纪要|旧要求|引用)(?:如下)?[：:]?$", lines[-1]):
        return True
    action = _start_action(task, orders)
    following = (s.strip() for s in re.split(r"[。！？!?；;\r\n]+", after))
    for i, clause in enumerate(filter(None, following)):
        # A separate job's changes do not cancel this wait.
        if task.title not in clause and any(t.title in clause for t in orders.values()
                                            if t.key != task.key and t.key not in task.dependencies):
            continue
        previous = i == 0 and re.search(r"上(?:面这|一)句|前一句|这(?:一)?(?:句|条)(?:要求)?", clause)
        if previous and re.search(r"例子|示例|转述|引用|不适用", clause):
            return True
        if _waives_wait(clause, task.title, action, immediate=i == 0):
            return True
    return False


def _statements(original):
    """Keep original offsets and ignore sentence boundaries inside quotations."""
    quoted = r"""“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|《[^》]*》|"[^"]*"|'[^']*'|\x60[^\x60]*\x60"""
    start = 0
    for match in re.finditer(rf"{quoted}|(?P<end>[。！？!?；;]|\.(?=\s|$)|[\r\n]+|\Z)", original):
        if not match.lastgroup:
            continue
        text = original[start:match.end()].strip()
        if text:
            yield start, match.end(), text
        start = match.end()


def _ordinary_sequence(rule, task, orders):
    """Only a complete ordering instruction is exempt from an extra evidence check."""
    completion = r"完成|提交|交付|写完|做完"
    action = _start_action(task, orders)
    for key in task.dependencies or orders:
        if key == task.key:
            continue
        source = _title_pattern(orders[key].title)
        if re.fullmatch(rf"请?(?:先|等到?|待|在)?(?:{completion}|写|做|起草|制作|整理)?{source}"
                        rf"(?:{completion}|通过(?:独审|独立复核|复核))?(?:，?然|之)?后[， ]*"
                        rf"(?:再|才能|才可(?:以)?){action}", rule.rstrip("。.!！；;").strip()):
            return True
    return False


def require_bindings(original, orders):
    """A planner may not drop a clear user prerequisite by omitting the field or excerpts."""
    dependent = [t for t in orders.values() if t.dependencies]
    sole = dependent[0] if len(dependent) == 1 else None
    for start, end, rule in _statements(original):
        if re.search(r"例如|比如|举例|例句|例子|^(?:引用|旧要求)", rule):
            continue
        # An explicit title still identifies its job if the planner omitted the edge too.
        text = rule.casefold()
        matches = [t for t in orders.values()
                   if (t is sole or t.title.casefold() in text) and explicit_gate(rule, t, orders)]
        if len(matches) != 1:
            continue
        task, = matches
        if rule in (task.start_conditions or {}).values():
            continue
        if _ordinary_sequence(rule, task, orders) or _withdrawn_wait(original[:start], original[end:], task, orders):
            continue
        # Do not select a source or grant access on behalf of the planner.
        raise HTTPException(422, "register the original prerequisite in start_conditions for its direct dependency")


def validate_source(original, task, orders):
    """Only accept a complete user clause already selected for both roles."""
    for key, rule in (task.start_conditions or {}).items():
        start = original.find(rule)
        end = start + len(rule)
        if (task.dependencies.count(key) != 1 or start < 0 or original.rfind(rule) != start
                or not any(text == rule for _, _, text in _statements(original))):
            raise HTTPException(422, "start condition needs a complete original statement and direct dependency")
        if not explicit_gate(rule, task, orders) or _withdrawn_wait(original[:start], original[end:], task, orders):
            raise HTTPException(422, "quote the explicit start prerequisite for this task, not a separate request")
        for item in (task, orders[key]):
            text = item.description
            passages = [text] if isinstance(text, str) else text.excerpts
            if not any(rule in line for line in passages):
                raise HTTPException(422, "select the same original condition for the source and its consumer")


def requirement(source_id, target, attempt_id):
    text = target["start_conditions"][source_id]
    name = target.get("reviewed_inputs", {}).get(source_id)
    key = fingerprint([target["project_id"], target["task_id"], source_id, attempt_id, text, name])
    return {"condition_id": key, "requirement": text, "artifact_name": name}


def for_review(tasks, attempt):
    source = attempt["task_id"]
    return [requirement(source, target, attempt["attempt_id"]) for target in tasks
            if source in target.get("start_conditions", {})]


def confirm(db, task, attempt, checks, accepted):
    """The reviewer cites the actual version. Do not add the quoted text to shared receipts."""
    if not checks:
        return {}
    if not current_input(db, task, attempt):
        raise HTTPException(409, "a more recent correction requires a new inspection")
    rules = {r["condition_id"]: r for r in for_review(db.list("tasks", "project_id", task["project_id"]), attempt)}
    saved = {}
    for key, check in checks.items():
        failure = HTTPException(409, "confirmation requires the independent review and its designated evidence")
        if not accepted or key not in rules or check.evidence_id not in attempt["evidence_ids"]:
            raise failure
        evidence = get(db, "evidence", check.evidence_id)
        item = get(db, "artifacts", evidence["artifact_id"])
        name = rules[key]["artifact_name"]
        quote = check.quote
        content = governance.host_artifact_bytes(item, attempt, task).decode("utf-8")
        if (name and item["name"] != name or not quote.strip() or content.count(quote) != 1):
            raise failure
        saved[key] = {"evidence_id": check.evidence_id, "artifact_id": item["artifact_id"],
                      "start": content.index(quote), "length": len(quote), "quote_hash": fingerprint(quote)}
    return {"confirmed_conditions": saved}


def accepted_source(db, source, aid, rid, *, registering=False):
    if not registering and (source["status"] != "DONE" or source["attempt_ids"][-1:] != [aid]):
        raise HTTPException(409, "not the latest accepted prerequisite")
    attempt = get(db, "attempts", aid)
    receipt = get(db, "host_reviews", rid)
    review = get(db, "reviews", rid)
    if (attempt["task_id"] != source["task_id"] or attempt.get("review_id") != rid
            or attempt["status"] != "SUBMITTED" or attempt.get("provider") != "host"
            or review["attempt_id"] != aid or review["reviewer_type"] != "HOST_INDEPENDENT"
            or review["conclusion"] != "PASSED" or review.get("unverified")
            or review != receipt["response"] or not receipt.get("evidence_stamps")
            or not receipt.get("artifact_stamps")):
        raise HTTPException(409, "current independent receipt required")
    return attempt, review, receipt


def _declined_revision(db, item, project_id):
    """Only a settled rejection or an unaccepted, cancelled edit leaves the original in force."""
    attempt = get(db, "attempts", item["attempt_id"])
    rid = attempt.get("review_id")
    if (not item.get("supersedes") or item["project_id"] != project_id
            or attempt.get("provider") != "host" or item["artifact_id"] not in attempt["artifact_ids"]):
        return False
    if attempt["status"] == "CANCELLED":
        task = get(db, "tasks", attempt["task_id"])
        if (task["project_id"] != project_id or task["status"] != "CANCELLED"
                or task["attempt_ids"][-1:] != [item["attempt_id"]]):
            return False
        if not rid:
            return not db.list("reviews", "attempt_id", item["attempt_id"])
    elif attempt["status"] != "SUBMITTED" or not rid:
        return False
    review = get(db, "reviews", rid)
    receipt = get(db, "host_reviews", rid)
    return (review["attempt_id"] == item["attempt_id"] and review["reviewer_type"] == "HOST_INDEPENDENT"
            and review["conclusion"] == "UNVERIFIED" and receipt["response"] == review
            and set(review["evidence_refs"]) == set(attempt["evidence_ids"])
            and receipt["artifact_stamps"].get(item["artifact_id"]) == governance.artifact_stamp(item))


def current_proof(db, source, target):
    """Return a version binding, or wait without blocking unrelated tasks."""
    if not source["attempt_ids"] or source["status"] != "DONE":
        return None
    aid = source["attempt_ids"][-1]
    try:
        rid = get(db, "attempts", aid).get("review_id")
        if not rid:
            return None
        attempt, review, receipt = accepted_source(db, source, aid, rid)
        rule = requirement(source["task_id"], target, aid)
        proof = review.get("confirmed_conditions", {}).get(rule["condition_id"])
        if not proof or not current_input(db, source, attempt):
            return None
        evidence = get(db, "evidence", proof["evidence_id"])
        if (evidence["evidence_id"] not in attempt["evidence_ids"]
                or evidence["artifact_id"] != proof["artifact_id"]):
            return None
        parent, item, raw = governance.reviewed(db, proof["artifact_id"], target["project_id"])
        if (parent["task_id"] != source["task_id"] or item["attempt_id"] != aid
                or rule["artifact_name"] and item["name"] != rule["artifact_name"]
                or receipt["artifact_stamps"].get(item["artifact_id"]) != governance.artifact_stamp(item)):
            return None
        family = item.get("logical_artifact_id", item["artifact_id"])
        if any((a.get("supersedes") == item["artifact_id"] or int(a["version"]) > int(item["version"]))
               and not _declined_revision(db, a, target["project_id"])
               for a in db.list("artifacts", "logical_artifact_id", family)):
            return None
        start, size = proof["start"], proof["length"]
        quote = raw.decode("utf-8")[start:start + size]
        if not quote.strip() or fingerprint(quote) != proof["quote_hash"]:
            return None
        return fingerprint([rule["condition_id"], aid, rid, proof, receipt["fingerprint"]])
    except (HTTPException, KeyError, TypeError, OSError, ValueError):
        return None


def binding(db, target, by_task):
    rules = target.get("start_conditions", {})
    if not rules:
        return {}
    result = {key: current_proof(db, by_task[key], target) for key in rules}
    return result if all(result.values()) else None


def require_current(db, task, row, tasks):
    if row["phase"] != "worker" or not task["dependencies"]:
        return
    # A claimed recipient can finish its pinned inputs. Every new start needs all
    # direct predecessors, even if only another consumer has an explicit condition.
    if any(w["claim_key"] == row["dispatch_id"] for w in db.list("host_work_orders", "task_id", task["task_id"])):
        return
    by_task = {t["task_id"]: t for t in tasks}
    if any(by_task[key]["status"] != "DONE" for key in task["dependencies"]):
        raise HTTPException(409, "prerequisite is under review")
    if task.get("start_conditions"):
        current = binding(db, task, by_task)
        if not current or row.get("condition_proofs") != current:
            raise HTTPException(409, "start condition is no longer independently confirmed")


def _possibly_started(slot):
    return bool(slot.get("message_id") or slot.get("start_checked") and not slot.get("stopped_before_start"))


def occupies_seat(slot, recheck):
    if slot["status"] != "SUPERSEDED":
        return True
    if not slot.get("inspection_changed") or not _possibly_started(slot):
        return False
    # A new owner correction can explicitly replace a prior unclaimed inspection
    # of the same source. It cannot replay it or implicitly replace a QA order.
    return not (recheck and slot.get("recheck") and not slot.get("rework")
                and slot["task_id"] == recheck["task_id"] and slot["supplement_id"] != recheck["message_id"])


def interrupted_order(source, slots):
    """Only the latest reservation can return to the same explicit inspection or QA flow."""
    if source["status"] != "UNVERIFIED" or not source["attempt_ids"]:
        return None
    latest = next((s for s in reversed(slots) if s["phase"] == "worker"
                   and s["task_id"] == source["task_id"] and s["attempt_id"] == source["attempt_ids"][-1]), None)
    if (latest and latest["status"] == "SUPERSEDED" and latest.get("inspection_changed")
            and (latest.get("recheck") or latest.get("rework"))):
        return latest
    return None


def resumable_order(source, slots):
    slot = interrupted_order(source, slots)
    return slot if slot and not _possibly_started(slot) else None


def _last_accepted(db, source):
    for aid in reversed(source["attempt_ids"]):
        rid = get(db, "attempts", aid).get("review_id")
        if rid and get(db, "reviews", rid)["conclusion"] == "PASSED":
            return aid, rid
    return None


def _can_restart(db, task):
    if task["status"] == "READY":
        return True
    if task["status"] != "UNVERIFIED" or not task["attempt_ids"]:
        return False
    if resumable_order(task, db.list("settings", "native_dispatch_project", task["project_id"])):
        return True
    attempt = get(db, "attempts", task["attempt_ids"][-1])
    return attempt["status"] in ("BLOCKED", "FAILED") or (
        attempt["status"] == "SUBMITTED" and attempt.get("review_id")
        and get(db, "reviews", attempt["review_id"])["conclusion"] != "PASSED")


def waiting(db, current, reviewer_for, retry_task_id=None):
    nodes, _, tasks = current
    by_node = {n["node_id"]: n for n in nodes}
    by_task = {t["task_id"]: t for t in tasks}
    pending = []
    for task in tasks:
        if (not task.get("start_conditions") or not _can_restart(db, task)
                or retry_task_id and retry_task_id != task["task_id"]):
            continue
        for key, text in task.get("start_conditions", {}).items():
            source = by_task[key]
            if source["status"] != "DONE" and not _can_restart(db, source) or current_proof(db, source, task):
                continue
            worker = by_node[source["node_id"]]
            reviewer = reviewer_for(worker, by_node, source.get("reviewer_node_id"))
            attempt_id, review_id = _last_accepted(db, source) or (None, None)
            if not review_id and source["status"] != "DONE":
                continue
            pending.append({"task_id": task["task_id"], "title": task["title"], "requirement": text,
                            "source_task_id": key, "source": source["title"], "responsible": worker["title"],
                            "reviewer": reviewer["title"], "attempt_id": attempt_id,
                            "review_id": review_id})
    return pending


def _note_context(db, source, note):
    from services.control_plane.host import _source_message
    from services.coordinator.core import OWNER, digest

    pid = source["project_id"]
    project = get(db, "projects", pid)
    _source_message(db, project)
    first_id = project["metadata"]["coordinator_command"].removeprefix("coordinator:")
    first = get(db, "coordinator_messages", first_id)
    session = get(db, "coordinator_sessions", first["session_id"])
    data = {k: note[k] for k in ("session_id", "thread_id", "content", "inspection_for")}
    data["dedupe_key"] = note["dedupe_key"].removeprefix("message:")
    ref = data["inspection_for"]
    if (note["role"] != "user" or note["owner_id"] != OWNER or session["harness"].lower() != "dsh"
            or note["thread_id"] != first["thread_id"] or note["session_id"] != first["session_id"]
            or ref["project_id"] != pid or ref["task_id"] != source["task_id"]
            or not note["content"].strip() or len(note["content"]) > 4000 or note["input_hash"] != digest(data)):
        raise HTTPException(409, "use the original thread and one explicit inspection reference")
    return {"message_id": note["message_id"], "content": note["content"]}


def _latest_note(db, source, *, inspection=None):
    notes = db.list("coordinator_messages", "inspection_for.task_id", source["task_id"])
    if not notes:
        return None
    note = notes[-1]
    if inspection is not None and note["inspection_for"] != inspection:
        raise HTTPException(409, "use a new note addressed to this accepted report")
    return _note_context(db, source, note)


def current_input(db, source, attempt):
    work = get(db, "host_work_orders", attempt["attempt_id"])
    return work["order"]["task_input"].get("supplement") == _latest_note(db, source)


def _waiting_for(tasks, source_id):
    return {t["task_id"] for t in tasks if source_id in t.get("start_conditions", {})
            and t["status"] in ("READY", "UNVERIFIED", "IN_PROGRESS")}


def record_note(db, note):
    """Save the correction and stop obsolete unclaimed seats in the same transaction."""
    ref = note["inspection_for"]
    sid, pid = ref["task_id"], ref["project_id"]
    source = get(db, "tasks", sid)
    _note_context(db, source, note)
    targets = _waiting_for(db.list("tasks", "project_id", pid), sid)
    if not targets or source["status"] not in ("DONE", "IN_PROGRESS", "UNVERIFIED"):
        raise HTTPException(409, "no pending work for this inspection")
    # A newer correction may arrive while the previous one is being checked.
    # Bind it to the most recent accepted record, never an arbitrary older round.
    last = _last_accepted(db, source)
    if last != (ref["attempt_id"], ref["review_id"]):
        raise HTTPException(409, "refer to the latest completed inspection")
    accepted_source(db, source, *last, registering=True)
    for slot in db.list("settings", "native_dispatch_project", pid):
        if slot["phase"] != "worker" or slot["status"] not in ("RESERVED", "STARTED"):
            continue
        # A blocked QA worker can have an ordinary retry before its first supplement.
        # Invalidate any unclaimed old worker for this source, including that retry.
        prior = slot["task_id"] == sid
        if slot["task_id"] not in targets and not prior:
            continue
        if any(w["claim_key"] == slot["dispatch_id"] for w in db.list("host_work_orders", "task_id", slot["task_id"])):
            continue
        if (prior and not slot.get("rework") and source["status"] == "UNVERIFIED"
                and source["attempt_ids"][-1] == slot["attempt_id"] == last[0]):
            db.update("tasks", sid, {"status": "DONE"})
        db.update("settings", slot["setting_id"], {"status": "SUPERSEDED", "inspection_changed": True})
        emit(db, pid, "HOST_PREREQUISITE_CHANGED", {"dispatch_id": slot["dispatch_id"]})


def pinned_before_recheck(db, source, item, work):
    """An already assigned ordinary recipient keeps only its exact historical input."""
    return any(s["task_id"] == source["task_id"]
               and (s.get("recheck") or {}).get("attempt_id") == item["attempt_id"]
               and work["created_at"] <= s["created_at"]
               for s in db.list("settings", "native_dispatch_project", source["project_id"]))


def reopen(db, pid, tasks, slots, update):
    """A scoped note can reopen the inspection, never decide it."""
    source = next((t for t in tasks if t["task_id"] == update.task_id), None)
    if not source or not _waiting_for(tasks, update.task_id):
        raise HTTPException(409, "no pending work for this inspection")
    # An unsuccessful newer inspection is the retry predecessor. The user's note still
    # refers to the last *accepted* report, never to a failed or unchecked replacement.
    if (source["status"] != "DONE" and not _can_restart(db, source)
            or _last_accepted(db, source) != (update.attempt_id, update.review_id)):
        raise HTTPException(409, "finish the current inspection and name the latest accepted report")
    attempt, _, receipt = accepted_source(db, source, update.attempt_id, update.review_id, registering=True)
    ref = {"project_id": pid, "task_id": update.task_id, "attempt_id": update.attempt_id, "review_id": update.review_id}
    note = _latest_note(db, source, inspection=ref)
    interrupted = resumable_order(source, slots)
    used = [s for s in slots if s.get("supplement_id") == update.message_id]
    if (note != {"message_id": update.message_id, "content": update.content}
            or used and (not interrupted or interrupted["supplement_id"] != update.message_id)):
        raise HTTPException(409, "use one new matching user note for this inspection in its original thread")
    for aid in attempt["artifact_ids"]:
        _, item, _ = governance.reviewed(db, aid, pid)
        if receipt["artifact_stamps"].get(aid) != governance.artifact_stamp(item):
            raise HTTPException(409, "prior original has changed")
        action = governance.release_action(item)
        if (db.list("settings", "setting_id", "isolated-release:" + aid)
                or any(d["status"] in ("PENDING", "APPROVED") and
                       action in (d.get("requested_action"), d.get("approved_action"))
                       for d in db.list("decisions", "project_id", pid))):
            raise HTTPException(409, "reconcile an existing delivery decision before rechecking")
    return db.update("tasks", update.task_id, {"status": "UNVERIFIED"})


def supplement(db, slot):
    if slot and slot.get("supplement_id"):
        note = _latest_note(db, get(db, "tasks", slot["task_id"]))
        if (not note or note["message_id"] != slot["supplement_id"]
                or fingerprint(note["content"]) != slot["supplement_fingerprint"]):
            raise HTTPException(409, "supplement changed after reservation")
        return note
