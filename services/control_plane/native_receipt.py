"""Project a review receipt from private Kernel records without exposing session or lease data."""
from datetime import datetime
import hashlib
import re

from fastapi import HTTPException

from services.control_plane.native_original_binding import original_binding

from packages.contracts.v2 import Usage
from services.control_plane import governance, native_admission, planning
from services.control_plane.codex_account import UNSENT_REASONS
from services.control_plane.host_common import fingerprint, get
from services.control_plane.planning import require


def submitted_answer_artifact(original, statement):
    """Reconstruct exactly the worker-supplied fields, not host defaults."""
    item = {"name": original["name"], "content": original["content"], "statement": statement}
    if "supersedes" in original:
        item["supersedes"] = original["supersedes"]
    return item


def verify_revision_stamps(db, attempt, assets, submitted=None):
    # New reviews have an immutable stamp; verify it even if a lineage field disappeared.
    if not attempt.get("submission_originals_ref") and not any(
            row.get("supersedes") for rows in (submitted or [], assets) for row in rows):
        return  # Unversioned historical submissions may predate the original receipt.
    stored = get(db, "host_work_orders", attempt["attempt_id"]).get("submission_originals")
    require(isinstance(stored, dict) and fingerprint(stored) == attempt.get("submission_originals_ref")
            and stored.get("artifacts") == [[r["artifact_id"], governance.artifact_stamp(r)] for r in assets]
            and (submitted is None or [r.get("supersedes") for r in submitted] == [r.get("supersedes") for r in assets]),
            "revision differs from submitted original", 403)


def result_usage(calls):
    if not all(c["status"] == "OBSERVED" for c in calls):
        return Usage().model_dump(mode="json")
    return {"status": "OBSERVED", "source_ref": "execution:" + fingerprint(calls),
            "input_tokens": sum(c["input_tokens"] for c in calls),
            "output_tokens": sum(c["output_tokens"] for c in calls)}


def _events(db, pid):
    after = 0
    while True:
        page = db.events(pid, after=after)
        for event in page["items"]:
            require(event["project_id"] == pid, "foreign native event", 403)
            yield event
        if page["next_cursor"] >= page["latest_cursor"]:
            return
        require(page["next_cursor"] > after, "incomplete native timeline", 403)
        after = page["next_cursor"]


def receipt_driver(record):
    """Only the two private broker formats; declarations never install a verifier."""
    driver = native_admission.recorded_driver(record)
    require(driver is native_admission.CODEX or driver.harness == "dsh",
            "unimplemented native receipt format", 403)
    return driver


def usage_refs(driver, sid, turn):
    # Callers supply the service-selected verifier, never a harness from a reply.
    return f"{driver.harness}:{turn}", f"{driver.harness}:{sid}:{turn}"


def external_metering(driver):
    # Kernel imported-cash=0 is not an invoice. This format has no verified external price.
    return ({} if driver is native_admission.CODEX else
            {**native_admission.source_stamp(driver), "external_cost_status": "PENDING", "external_billed_micros": None})


def bound_usage(driver, sid, turn, usage):
    ref, source = usage_refs(driver, sid, turn)
    return (isinstance(turn, str) and bool(turn) and usage.ref == ref and
            usage.from_dot is None and usage.cash_micros == 0 and
            ((usage.status == "OBSERVED" and usage.source_ref == source) or
             (usage.status == "UNAVAILABLE" and usage.source_ref is None)))


def _channel(db, pid, entry, closed, legacy):
    usage, driver = entry["usage"], receipt_driver(entry)
    actor, ref = entry["actor"], usage["ref"]
    identity = planning.participant(db, actor)["identity"]
    sid, prefix = identity["provider_session_id"], driver.harness + ":"
    turn = ref.removeprefix(prefix)
    require(identity["harness"] == driver.harness and ref.startswith(prefix) and turn
            and usage.get("from_dot") is None and not usage["cash_micros"] and not entry.get("conflict"),
            "unverified native usage", 403)
    if driver is not native_admission.CODEX:
        require(entry.get("external_cost_status") == "PENDING"
                and "external_billed_micros" in entry and entry["external_billed_micros"] is None
                and usage["status"] == "OBSERVED", "unverified external metering", 403)
    if usage["status"] == "OBSERVED":
        require(usage["source_ref"] == usage_refs(driver, sid, turn)[1]
                and entry["charged"] == usage["input_tokens"] + usage["output_tokens"],
                "inconsistent native measurement", 403)
    else:
        require(usage["status"] == "UNAVAILABLE" and not usage["source_ref"]
                and usage["input_tokens"] is None and usage["output_tokens"] is None
                and entry["charged"] == entry["reserved"], "invalid unavailable usage", 403)
    # Only a previous, observed deployment may lack a sealed turn. Never accept an
    # unmeasured legacy turn as proof of an authenticated action.
    if legacy and "receipt" not in closed and "channel" not in entry:
        require(driver is native_admission.CODEX and usage["status"] == "OBSERVED", "unmeasured historical turn", 403)
        return
    require(closed["receipt"] == fingerprint(entry), "changed native execution", 403)
    if entry["status"] == "APPLIED":
        require(entry["channel"] == fingerprint([pid, actor, sid, entry["key"], ref, entry["reply"]]),
                "native action missing channel evidence", 403)


def history(db, state, *, checkpoint=False, interrupted=None):
    """Match the ledger one-to-one against independent reservation and settlement events."""
    pid, work = state["project_id"], state["engineering"]
    timeline, operations, reopened = {}, [], []
    bookings = set()
    prior = {r["original"]["authorization"] for r in state.get("prior_rounds", [])}
    names = {"HOST_ATTEMPT_CLAIMED": "claim", "HOST_RESULT_SUBMITTED": "submit", "HOST_REVIEW_SUBMITTED": "review"}
    for event in _events(db, pid):
        payload = event["payload"]
        name = names.get(event["event_type"])
        if event["event_type"] == "WORKBENCH_UPDATED":
            op = payload.get("operation")
            if (work.get("iteration") and payload.get("authorization") != state["authorization"]
                    and op in ("reserve", "execution", "cancel_reserve", "isolate_review", "isolate_close",
                                "reopen_accepted_order", "renew_seats", "stop_temporary")):
                require(payload.get("authorization") in prior, "unrecognized execution round", 403)
                continue
            if op in ("reopen_accepted_order", "renew_seats", "stop_temporary"):
                reopened.append((len(operations), payload))
            if op == "reserve":
                key = payload.get("key")
                require(isinstance(key, str) and key and key not in bookings, "invalid or duplicate native reservation", 403)
                bookings.add(key)
            if op in ("reserve", "execution", "isolate_review", "isolate_close"):
                operations.append(payload)
            if op == "cancel_reserve":
                key = payload.get("key")
                matches = [r for r in operations if r.get("key") == key]
                previous = matches[0] if len(matches) == 1 else {}
                receipt = payload.get("receipt")
                failure = payload.get("failure")
                in_wave = payload.get("batch") and previous.get("batch") == payload["batch"]
                require(previous.get("operation") == "reserve" and (previous is operations[-1] or in_wave)
                        and previous.get("key") == payload.get("key")
                        and previous.get("authorization") and previous["authorization"] == payload.get("authorization")
                        and isinstance(receipt, str) and re.fullmatch(r"[0-9a-f]{64}", receipt)
                        and previous.get("receipt") == receipt and payload.get("status") == "NOT_STARTED"
                        and isinstance(failure, str) and failure in UNSENT_REASONS,
                        "invalid unsent reservation cancellation", 403)
                operations.remove(previous)
            if op == "start":
                name = op
        if name:
            timeline.setdefault(payload["attempt_id"], []).append((name, event))
    active = work.get("execution_link", {})
    expected = []
    if correction := active.get("correction"):
        expected.append((2 * active["turns"], dict(operation="reopen_accepted_order", task_id=correction["task"],
                         digest=active["digest"], authorization=state["authorization"],
                         prior_review=correction["prior_review"], report_review=correction["review"])))
    for rotation in work.get("seat_links", []):
        expected.append((2 * rotation["turns"], dict(operation="renew_seats", stage="ACTIVE",
                         digest=rotation["digest"], authorization=state["authorization"])))
    if stop := work.get("seat_stop"):
        # An interrupted call can still have a reservation without a settlement when the owner stops rotations.
        turns, pending_key = stop["turns"], stop["pending"]
        require(type(turns) is int and 0 <= turns <= len(work["execution"]), "invalid stop boundary", 403)
        if pending_key is not None:
            require(turns and work["execution"][turns - 1]["key"] == pending_key,
                    "wrong stop reservation", 403)
        position = 2 * turns - int(pending_key is not None)
        expected.append((position, dict(operation="stop_temporary", stage="ACTIVE",
                         digest=fingerprint(stop), authorization=state["authorization"])))
    require(reopened == expected, "changed correction event", 403)
    ledger = work["execution"]
    measured=[]
    for t in state["calls"]:
        if t.get("usage"):
            measured.append(t["usage"]["ref"])
        elif work.get("implementation_generation"):
            from .dsh_cold_accept import held_stamp
            held_stamp(db,state,t)  # sole verified historic unknown is NOT evidence
        else:
            require(False,"ordinary planning usage missing",403)
    refs=set(measured)
    require(len(refs) == len(measured) and len({t["key"] for t in ledger}) == len(ledger),
            "duplicate native execution", 403)
    previous = 0 if work.get("iteration") else (
        len(ledger) if checkpoint else work.get("execution_link", {}).get("turns", 0))
    # The reviewer re-reads the originals inside its own still-reserved turn.
    if interrupted is not None:
        require(checkpoint and ledger[-1] == interrupted and interrupted["status"] == "RESERVED",
                "not the last reservation", 403)
    pending = bool((not checkpoint or interrupted is not None) and ledger and ledger[-1]["status"] == "RESERVED")
    grouped = any(t.get("dispatch", {}).get("batch") for t in ledger)
    if grouped:
        from .native_parallel import correlated_log
        pairs = correlated_log(ledger, operations)
        require(not checkpoint or all(close is not None or (interrupted is not None and t == interrupted)
                    for t, (_, close) in zip(ledger, pairs, strict=True)), "unsettled native wave", 403)
    else:
        require(len(operations) == 2 * len(ledger) - int(pending), "incomplete execution log", 403)
        pairs = [(operations[i], operations[i+1] if i+1 < len(operations) else None)
                 for i in range(0, len(operations), 2)]
    for i, (t, (reserved, closed)) in enumerate(zip(ledger, pairs, strict=True)):
        require(reserved["operation"] == "reserve" and reserved["key"] == t["key"],
                "native reservation mismatch", 403)
        if closed is None:
            require(t["status"] == "RESERVED" and reserved["receipt"] == fingerprint(t),
                    "changed outstanding reservation", 403)
            continue
        if closed["operation"] in ("isolate_review", "isolate_close"):
            link = work["execution_link"]
            if link.get("correction"):
                prior_link = work["correction_history"]["link"]
                require(link["previous"] == prior_link["digest"], "changed correction predecessor", 403)
                link = prior_link
            if closed["operation"] == "isolate_close":
                require(link.get("acceptance_recovery") and "acceptance_history" in work,
                        "missing acceptance confirmation", 403)
                ticket = link["interrupted_close"]
            else:
                if link.get("acceptance_recovery"):
                    history = work["acceptance_history"]
                    require(link["previous"] == history["link"]["digest"], "changed previous review link", 403)
                    link = history["link"]
                if i != link["turns"] - 1:
                    history = work["development_history"]
                    require("prior_stage" in history and link["previous"] == history["link"]["digest"],
                            "unverified earlier interruption", 403)
                    link = history["link"]
                ticket = link["interrupted_review"]
            require(link["development_recovery"] and link["method"] == "WINDOWS_HELLO" and i == link["turns"] - 1
                    and t == dict(ticket, status="OUTCOME_UNKNOWN", charged=ticket["reserved"])
                    and closed["link"] == link["digest"] and closed["key"] == ticket["key"]
                    and reserved["receipt"] == fingerprint(ticket) and closed["receipt"] == fingerprint(t),
                    "unverified interrupted turn", 403)
            continue
        require(closed["operation"] == "execution" and closed["key"] == t["key"]
                and closed["status"] == t["status"] and t["status"] in ("APPLIED", "REJECTED")
                and t["usage"]["ref"] not in refs, "native settlement mismatch", 403)
        _channel(db, pid, t, closed, i < previous)
        refs.add(t["usage"]["ref"])
    return timeline


def _submission(db, work, attempt, result, submit):
    aid, tid = attempt["attempt_id"], attempt["task_id"]
    actor, key = attempt["capability_id"], submit["key"]
    stored = db.list("host_results", "dedupe_key", f"{aid}:{key}")
    require(len(stored) == 1, "missing native submission", 403)
    row = stored[0]
    raw, response = row["result"], row["response"]
    # Until the next successful claim, a question or a rejected re-claim still
    # carries the returned attempt ID. Reproduce only its submission-time usage.
    calls = []
    for t in work["execution"]:
        if t["task"] == tid and t["actor"] == actor and t["attempt"] == aid:
            calls.append(t["usage"])
        if t["key"] == key:
            break
    require(row["fingerprint"] == fingerprint(raw) and raw["identity"] == attempt["host_identity"]
            and raw["attempt_id"] == response["attempt_id"] == aid
            and raw["trace_id"] == raw["idempotency_key"] == attempt["trace_id"] == result["trace_id"] == key
            and raw["status"] == response["status"] == attempt["status"] == "SUBMITTED"
            and result["usage"] == response["usage"] == attempt["usage"] == raw["usage"] == result_usage(calls),
            "submission does not match native result", 403)
    artifacts, evidence = attempt["artifact_ids"], attempt["evidence_ids"]
    require(artifacts and artifacts == response["artifact_ids"] == result["artifact_ids"] == submit["result"]["artifacts"]
            and evidence == response["evidence_ids"] == result["evidence_ids"]
            and len(artifacts) == len(evidence) == len(raw["artifacts"]) == len(raw["evidence"]),
            "wrong native submission references", 403)
    items = []
    assets = [get(db, "artifacts", artifact) for artifact in artifacts]
    verify_revision_stamps(db, attempt, assets, raw["artifacts"])
    for i, (artifact, eid) in enumerate(zip(artifacts, evidence, strict=True)):
        original, statement = raw["artifacts"][i], raw["evidence"][i]
        item, proof = assets[i], get(db, "evidence", eid)
        require(item["artifact_id"] == artifact == proof["artifact_id"] and item["attempt_id"] == aid
                and item["name"] == original["name"] and item["host_identity"] == raw["identity"]
                and item["sha256"] == hashlib.sha256(original["content"].encode()).hexdigest()
                and proof["attempt_id"] == aid and proof["task_id"] == tid and proof["evidence_id"] == eid
                and statement == {"artifact_index": i, "statement": proof["statement"]},
                "changed native artifact or evidence", 403)
        items.append(submitted_answer_artifact(original, proof["statement"]))
    if "channel" not in submit:
        require(submit["reply"] == fingerprint(dict(action="submit", summary=raw["summary"], artifacts=items)),
                "unmatched historical reply", 403)


def _timing(ledger, attempt, events, started):
    claim, final = ledger[0], ledger[-1]
    together = len(ledger) == 2
    requested = together or claim["result"].get("pending") == "start"
    variants = [{"start": True}] if requested else [{}, {"start": False}]
    copies = [{}, {"copy": False}] + ([{"copy": True}] if requested else [])
    require(claim["reply"] in {fingerprint(dict(action="claim", **s, **c)) for s in variants for c in copies}
            and not (together and claim["result"].get("pending") == "start"), "missing personal start", 403)
    times = [claim["at"], attempt["created_at"], events[0][1]["created_at"]]
    if not together:
        times.extend([claim["settled_at"], ledger[1]["at"]])
    times.extend([started, events[1][1]["created_at"], ledger[-2]["settled_at"], final["at"],
                  events[2][1]["created_at"], final["settled_at"]])
    stamps = [datetime.fromisoformat(value) for value in times]
    require(stamps == sorted(stamps), "invalid native action times", 403)


def execution_channel(work, tid, *, attempt_id=None):
    """Select only the channel authorized for this order and historical attempt."""
    if attempt_id and work.get("execution_link", {}).get("correction", {}).get("task") == tid:
        saved = work["correction_history"]
        if attempt_id in saved["task"]["attempt_ids"]:
            work = dict(work, execution_link=saved["link"], seat_links=[])
    for link in reversed(work.get("seat_links", [])):
        if tid in link["prior_bindings"]:
            return link
    if "dispatch_history" in work and tid not in work["delegated"]:
        return work["dispatch_history"]["link"] or original_binding(work)
    from .planning.delegation import retained
    if retained(work, tid):
        history = work["development_history"]
        prior = history.get("prior_stage", {})
        if retained(prior, tid):
            history = prior["development_history"]
        return history["link"] or original_binding(work)
    from .native_implementation_generation import current as implementation_link
    link = implementation_link(work) or work.get("execution_link") or original_binding(work)
    if link.get("correction") and tid in link["frozen"]:
        return work["correction_history"]["link"]
    return link


def _attempt(db, state, task, attempt, events, number):
    pid, tid, aid = state["project_id"], task["task_id"], attempt["attempt_id"]
    work = state["engineering"]
    receipt = work["receipt"]
    binding = state["bindings"][tid]
    actor = binding["handoff"]["receiver"]
    identity = planning.participant(db, actor)["identity"]
    channel = execution_channel(work, tid, attempt_id=aid)
    driver = receipt_driver(channel)
    saved = get(db, "host_work_orders", aid)
    order = saved["order"]
    require([name for name, _ in events] == ["claim", "start", "submit"]
            and len({e["event_id"] for _, e in events}) == 3, "native timeline missing or out of order", 403)
    source, result = events[0][1]["payload"], events[2][1]["payload"]
    require(actor == attempt["capability_id"] == fingerprint(identity)
            and order["identity"] == source["identity"] == result["identity"] == attempt["host_identity"] == identity
            and identity["harness"] == driver.harness and attempt["session_id"] == identity["provider_session_id"]
            and order["project_id"] == task["project_id"] == pid and order["task_input"]["planning"] == binding["handoff"]
            and order["task_id"] == attempt["task_id"] == saved["task_id"] == tid
            and order["attempt_id"] == saved["attempt_id"] == aid == task["attempt_ids"][number - 1]
            and receipt["action"] == "approve" and receipt["method"] == "WINDOWS_HELLO"
            and receipt["decision"] == state["decision"], "native claim or approval mismatch", 403)
    previous = task["attempt_ids"][number - 2] if number > 1 else None
    prior_review = None
    retired = execution_channel(work, tid).get("expired", {})
    if previous and previous in retired:
        prev = get(db, "attempts", previous)
        require(prev["status"] == "CANCELLED" and prev["task_id"] == retired[previous] == tid
                and not prev.get("review_id") and not order["task_input"].get("prior_review")
                and prev["lease_expires_at"] is None and not prev["artifact_ids"] and not prev["evidence_ids"],
                "invalid retired claim", 403)
    elif previous:
        prev = get(db, "attempts", previous)
        prior_review = prev["review_id"]
        prior = get(db, "reviews", prior_review)
        correction = work.get("execution_link", {}).get("correction", {})
        amended = (correction.get("task") == tid and correction["attempt"] == previous
                   and prior_review == correction["prior_review"] and "correction_history" in work)
        require(prev["task_id"] == tid and prior["attempt_id"] == previous
                and prior["conclusion"] == ("PASSED" if amended else "UNVERIFIED")
                and order["task_input"]["prior_review"] == {k: prior[k] for k in
                     ("review_id", "conclusion", "findings", "unverified", "evidence_refs")},
                "prior native review mismatch", 403)
    require(order["task_input"].get("previous_attempt_id") == previous
            and attempt["execution_round_seq"] == number, "wrong native round", 403)
    ledger = [e for e in work["execution"] if e["attempt"] == aid and e["status"] == "APPLIED"
              and e["action"] in ("claim", "start", "submit")]
    require([t["action"] for t in ledger] in (["claim", "submit"], ["claim", "start", "submit"])
            and ledger[0]["key"] == saved["claim_key"]
            and all(t["actor"] == actor and t["task"] == tid and receipt_driver(t) is driver for t in ledger), "missing native actions", 403)
    _timing(ledger, attempt, events, work["started"][aid])
    _submission(db, work, attempt, result, ledger[-1])
    return ledger, previous, prior_review


def returned(db, state, task, timeline):
    """No transfer until every closed round has its original submission and independent return."""
    require(set(timeline) == set(task["attempt_ids"]) == set(state["engineering"]["started"]),
            "unaccounted native attempts", 403)
    returned_attempts(db, state, task, timeline)


def returned_attempts(db, state, task, timeline):
    reviewer = current_roles(state)["reviewer"]
    for number, aid in enumerate(task["attempt_ids"], 1):
        reviewed_attempt(db, state, task, aid, timeline[aid], number, reviewer, accepted=False)


def reviewed_attempt(db, state, task, aid, events, number, reviewer, *, accepted):
    """Check one closed attempt against the role and binding in force at its submission."""
    conclusion = "PASSED" if accepted else "UNVERIFIED"
    response = "PASSED" if accepted else "CHANGES_REQUESTED"
    attempt = get(db, "attempts", aid)
    ledger, _, _ = _attempt(db, state, task, attempt, events[:-1], number)
    try:
        for key in attempt["artifact_ids"]:
            governance.host_artifact_bytes(get(db, "artifacts", key), attempt, task)
    except OSError:
        raise HTTPException(409, "returned artifact unavailable") from None
    name, event = events[-1]
    payload = event["payload"]
    rid = attempt["review_id"]
    review, host = get(db, "reviews", rid), get(db, "host_reviews", rid)
    judges = [t for t in state["engineering"]["execution"] if t["attempt"] == aid
              and t.get("action") == "review" and t["status"] == "APPLIED"]
    require(len(judges) == 1 and name == "review" and payload["independent"] and payload["accepted"] is accepted
            and payload["review_id"] == rid == review["review_id"] and review["attempt_id"] == aid
            and review["reviewer_type"] == "HOST_INDEPENDENT" and review["reviewer_id"] == reviewer
            and review["host_identity"] == planning.participant(db, reviewer)["identity"]
            and review["evidence_refs"] == attempt["evidence_ids"] and host["response"] == review
            and host["artifact_stamps"] == {k: governance.artifact_stamp(get(db, "artifacts", k))
                                          for k in attempt["artifact_ids"]}
            and host["evidence_stamps"] == {k: fingerprint(get(db, "evidence", k)) for k in attempt["evidence_ids"]},
            "missing independent review", 403)
    judge = judges[0]
    stamps = [datetime.fromisoformat(value) for value in
              (ledger[-1]["settled_at"], judge["at"], event["created_at"], judge["settled_at"])]
    require(judge["actor"] == reviewer and judge["task"] == task["task_id"]
            and judge["result"]["review"] == rid and judge["key"] == review["trace_id"]
            and host["dedupe_key"] == f"{aid}:{judge['key']}"
            and judge["result"]["conclusion"] == review["conclusion"] == conclusion
            and judge["reply"] == fingerprint(dict(action="review", conclusion=response,
                                                   reason=review["findings"][0]["reason"]))
            and stamps == sorted(stamps),
            "inconsistent independent review" if accepted else "inconsistent independent return", 403)


def _with_supplements(state, task, attempt, record):
    """Reconstruct the review-only appendix. The original submission is never replaced."""
    if record.get("more"):
        # The signed appendix is bound to the last page. Re-read all preceding pages first.
        return record
    from services.control_plane.native_reconnect import roles
    work = state["engineering"]
    tid, aid = task["task_id"], attempt["attempt_id"]
    author = state["bindings"][tid]["handoff"]["receiver"]
    reviewer = roles(state)["reviewer"]
    applied = [t for t in work["execution"] if t["status"] == "APPLIED"]
    for i, request in enumerate(applied):
        if request["attempt"] != aid or request["action"] != "request_evidence":
            continue
        mid = request["result"]["question"]
        msg = work["messages"][mid]
        require(request["task"] == tid == msg["task_id"] and msg["id"] == mid
                and reviewer == request["actor"] == msg["sender"]
                and author == attempt["capability_id"] == msg["target"] and author != reviewer
                and msg["status"] == "CLOSED" and not record.get("more")
                and request["result"]["original"] == fingerprint(record)
                and request["reply"] == fingerprint(dict(action="request_evidence", text=msg["text"])),
                "invalid evidence request or changed original", 403)
        # history() verifies both settled turns against their private channels and the event log.
        turns = [t for t in applied[i + 1:] if t["result"].get("message_id") == mid]
        require([t["action"] for t in turns] == ["answer", "close"]
                and turns[0]["actor"] == author and turns[1]["actor"] == reviewer
                and turns[0]["reply"] == fingerprint(dict(action="answer", text=msg["answer"]))
                and turns[1]["reply"] == fingerprint(dict(action="close")),
                "unverified evidence response", 403)
        item = {"id": mid, "question": msg["text"], "answer": msg["answer"]}
        record = {**record, "supplements": [*record.get("supplements", []), item]}
    return record


def _verify(db, state, task, attempt, record):
    pid, tid, aid = state["project_id"], task["task_id"], attempt["attempt_id"]
    work = state["engineering"]
    receipt = work["receipt"]
    binding = state["bindings"][tid]
    events = history(db, state)[aid]
    ledger, previous, prior_review = _attempt(db, state, task, attempt, events, len(task["attempt_ids"]))
    artifacts = [item["id"] for item in record["artifacts"]]
    evidence = [item["evidence_id"] for item in record["evidence"]]
    require(record["attempt_id"] == aid and artifacts == attempt["artifact_ids"] and evidence == attempt["evidence_ids"],
            "wrong originals for native receipt", 403)
    link = execution_channel(work, tid)
    data = {
        "verifier": "kernel.native.v1", "project_id": pid, "task_id": tid, "attempt_id": aid,
        "round": attempt["execution_round_seq"], "previous_attempt_id": previous, "previous_review_id": prior_review,
        "approval": receipt["digest"], "version": receipt["version"], "binding": binding["stamp"],
        "initial_decision": receipt["decision"], "decision": binding["handoff"]["decision"],
        "assignment_version": binding["handoff"]["version"],
        "channel_receipt": link["digest"],
        "receiver": binding["handoff"]["receiver"], "claimant": fingerprint(events[0][1]["payload"]["identity"]),
        "submitter": fingerprint(events[2][1]["payload"]["identity"]),
        "events": [{"action": action, **{k: e[k] for k in ("event_id", "cursor", "created_at")}}
                   for action, e in events],
        "turns": [{"action": t["action"], "status": t["status"], "digest": fingerprint(t),
                   "usage": t["usage"]["status"]} for t in ledger],
        "artifacts": artifacts, "evidence": evidence, "record_digest": fingerprint(record),
        "results": {"approved_assignment": True, "private_channel": True, "ordered_events": True,
                    "same_holder": True, "originals": True},
    }
    from .native_deliveries import correction_for, page
    originals = ledger[-1]["result"].get("originals")
    require(originals or not correction_for(state, tid), "missing correction delivery receipt", 403)
    if originals:
        current = page(db, state, binding["handoff"]["receiver"], task, aid)
        require(not current["more"] and originals == dict(digest=current["digest"], pages=current["page"]),
                "changed professional delivery", 403)
        data["delivered_originals"] = originals
    return {**data, "id": fingerprint(data)}


def verified_record(db, state, task, attempt, record):
    try:
        record = _with_supplements(state, task, attempt, record)
        return {**record, "native_receipt": _verify(db, state, task, attempt, record)}
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise HTTPException(403, "incomplete native receipt") from None


def current_roles(state):
    from .native_reconnect import roles
    return roles(state)
