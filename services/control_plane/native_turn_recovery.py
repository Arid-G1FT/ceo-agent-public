"""Crash evidence for ONE native request. No public endpoint, model calls, dispatch, or owner actions.

A broker terminal is not a DB commit, and a host submission is not an accepted delivery.
Only the private broker may call record_terminal, before interpreting/executing its answer.
"""
import json

from fastapi import HTTPException

from services.control_plane.native_original_binding import require_original

from . import native_admission
from . import governance, native_receipt
from .codex_session import Reply
from .host_common import fingerprint, get, locked
from .planning import participant, require

TABLE = "native_turn_terminals"
ACTIONS = frozenset(("submit", "review", "files", "claim", "start", "heartbeat", "copy", "more",
                     "delivery_next", "request_evidence", "ask", "answer", "close"))


class DuplicateProvider(HTTPException):
    """Positive evidence that the returned provider turn already identifies another ticket."""
    def __init__(self):
        super().__init__(status_code=409, detail="native terminal already belongs to a different request")


def _events_for_request(db, pid, authorization, key):
    # Two indexed ranges instead of replaying a project's entire event stream for every model turn.
    query = """SELECT data, cursor FROM events WHERE project_id=?
         AND json_extract(data, '$.payload.authorization')=? AND json_extract(data, '$.payload.key')=?
         UNION ALL SELECT data, cursor FROM events WHERE project_id=?
         AND json_extract(data, '$.event_type')='PLANNING_APPROVED' AND json_extract(data,'$.payload.authorization')=?
         ORDER BY cursor"""
    with db.connect() as conn:
        for row in conn.execute(query, (pid, authorization, key, pid, authorization)):
            item = json.loads(row["data"])
            require(item["project_id"] == pid, "foreign native event", 403)
            yield item


def _context(db, pid, authorization, key):
    state = get(db, "planning_cases", pid)
    require(bool(authorization) and state["project_id"] == pid and state["authorization"] == authorization,
            "not the original authorization", 403)
    work = state["engineering"]
    rows = [t for t in work.get("execution", ()) if t["key"] == key]
    require(len(rows) == 1, "request is absent or ambiguous", 409)
    entry, approval = rows[0], work["receipt"]["digest"]
    require(bool(approval) and entry.get("dispatch", {}).get("approval") == approval,
            "request not dispatched under this approval", 403)
    reserves, settlements, terminals, approved = [], [], [], False
    for event in _events_for_request(db, pid, authorization, key):
        data = event["payload"]
        if data.get("authorization") != authorization:
            continue
        if event["event_type"] == "PLANNING_APPROVED" and (
                data.get("receipt") == approval and data.get("decision") == state["approval"]):
            approved = True
        if event["event_type"] == "NATIVE_TURN_RECORDED" and data.get("key") == key:
            require(reserves and not settlements, "misplaced terminal receipt", 403)
            terminals.append((event["event_id"], data.get("stamp")))
        if event["event_type"] != "WORKBENCH_UPDATED" or data.get("key") != key:
            continue
        if data.get("operation") == "reserve":
            require(approved, "booking before approval", 403)
            reserves.append(data)
        elif data.get("operation") in ("execution", "isolate_review", "isolate_close", "cancel_reserve"):
            require(reserves, "terminal event preceded booking", 403)
            settlements.append(data)
    require(approved and len(reserves) == 1, "missing original approval or reservation", 403)
    pending = entry["status"] == "RESERVED"
    require((pending and not settlements and reserves[0]["receipt"] == fingerprint(entry)) or
            (not pending and len(settlements) == 1 and settlements[0]["operation"] != "cancel_reserve"
             and settlements[0].get("receipt") == fingerprint(entry)), "request ledger mismatch", 403)
    rid = _receipt_id(pid, authorization, key)
    row = _existing(db, rid)
    require(terminals == ([(rid, row["stamp"])] if row else []), "terminal event or private receipt missing", 403)
    return state, entry, approval, reserves[0]["receipt"], row


def _receipt_id(pid, authorization, key):
    return fingerprint(["native-terminal/1", pid, authorization, key])


def _existing(db, rid):
    try:
        row = db.get(TABLE, rid)
    except KeyError:
        return None
    payload = row["record"]
    require(row["stamp"] == fingerprint(payload) and row["terminal_id"] == rid ==
            _receipt_id(payload["project"], payload["authorization"], payload["key"])
            and row["provider_ref"] == payload["provider_ref"], "changed native terminal", 403)
    return row


def record_terminal(db, project_id, authorization, ticket, reply, *, seat, before_apply=False, driver=native_admission.CODEX):
    """Persist evidence, not the answer. Repeated identical notifications are idempotent.

    'seat' is the authenticated broker correlation, NOT input from a worker's answer. A
    lost terminal, unreadable reply, or DB lock cannot authorize sending a new request.
    """
    from .native_late_receipt import LateTerminal
    late = isinstance(reply,LateTerminal)
    require(isinstance(reply, (Reply,LateTerminal)) and isinstance(reply.turn, str) and reply.turn, "not a broker terminal", 403)
    with db.transaction():
        locked(db)
        state, entry, approval, reserve, old = _context(db, project_id, authorization, ticket["key"])
        require(reserve == fingerprint(ticket) and ticket["status"] == "RESERVED", "wrong original ticket", 403)
        if before_apply:
            # The first durable observation owns the application boundary. A genuinely late
            # transport delivery may not act after an original-broker lookup won this race.
            require(entry["status"] == "RESERVED" and not old, "original request already recorded; reconcile, do not replay", 409)
        actor = ticket["actor"]
        identity = participant(db, actor)["identity"]
        usage = reply.usage
        require(driver is native_receipt.receipt_driver(require_original(state["engineering"]))
                and seat and identity["harness"] == driver.harness and seat == identity["provider_session_id"]
                and native_receipt.bound_usage(driver, seat, reply.turn, usage), "unbound native terminal", 403)
        # Only the original Codex broker has a reviewed late-terminal lookup.
        require(not late or driver is native_admission.CODEX, "unsupported late terminal source", 403)
        observed_ref = fingerprint([project_id, usage.ref])
        rid = _receipt_id(project_id, authorization, ticket["key"])
        action = reply.action if late else (reply.answer.get("action") if type(reply.answer) is dict else None)
        require(not late or bool(ticket.get("dispatch",{}).get("original_broker")), "not a tracked request", 403)
        proof = dict(project=project_id, authorization=authorization, approval=approval, key=ticket["key"],
                     reservation=reserve, actor=actor, task=ticket["dispatch"].get("task"),
                     attempt=ticket["attempt"], provider_ref=observed_ref, turn=reply.turn,
                     action=action if type(action) is str and action in ACTIONS else None,
                     answer_digest=reply.answer_digest if late else fingerprint(reply.answer), usage=dict(status=usage.status,
                     input_tokens=usage.input_tokens, output_tokens=usage.output_tokens))
        if driver is not native_admission.CODEX:
            proof.update(native_receipt.external_metering(driver), seat=fingerprint([actor, seat]))
        if old is not None and "origin" in old["record"]:
            proof["origin"] = old["record"]["origin"]
        elif old is None and late:
            proof["origin"] = "ORIGINAL_BROKER_AFTER_DISCONNECT"
        if old is not None:
            require(proof == old["record"], "conflicting duplicate terminal", 409)
            return old["stamp"]
        require(entry == ticket, "late terminal on a closed reservation", 409)
        # A turn reused by a sibling or a prior recorded planning/execution call is not evidence.
        if db.list(TABLE, "provider_ref", observed_ref) or any(r.get("usage", {}).get("ref") == usage.ref
                for r in [*state.get("calls", []), *state["engineering"]["execution"]]):
            raise DuplicateProvider()
        stamp = fingerprint(proof)
        db.insert(TABLE, dict(terminal_id=rid, provider_ref=observed_ref, stamp=stamp, record=proof))
        db.event(project_id, "NATIVE_TURN_RECORDED", {"key": ticket["key"], "authorization": authorization,
                 "stamp": stamp}, rid)
        return stamp


def _effect(db, proof):
    """Check the exact committed host row. Never infer publication from a task's latest status."""
    aid, key, tid = proof["attempt"], proof["key"], proof["task"]
    if not (aid and tid and proof["action"] in ("submit", "review")):
        return "UNVERIFIED"
    submit = proof["action"] == "submit"
    table = "host_results" if submit else "host_reviews"
    rows = db.list(table, "dedupe_key", f"{aid}:{key}")
    if not rows:
        return "UNVERIFIED"
    require(len(rows) == 1 and get(db, "tasks", tid)["project_id"] == proof["project"]
            and get(db, "attempts", aid)["task_id"] == tid, "misbound host effect", 403)
    row, identity = rows[0], participant(db, proof["actor"])["identity"]
    result = row["response"]
    require(result["attempt_id"] == aid, "crossed host attempt", 403)
    if submit:
        body = row["result"]
        require(row["fingerprint"] == fingerprint(body) and body["attempt_id"] == aid and
                body["identity"] == identity and body["idempotency_key"] == body["trace_id"] == key and
                body["status"] == result["status"] == "SUBMITTED", "invalid original submission", 403)
        return "SUBMISSION_RECORDED"
    require(result["host_identity"] == identity and result["trace_id"] == key and
            row["review_id"] == result["review_id"] and get(db, "reviews", row["review_id"]) == result,
            "invalid original review", 403)
    return "REVIEW_RECORDED"


def _delivery(db, proof, effect):
    if effect != "SUBMISSION_RECORDED":
        return "UNVERIFIED"
    attempt = get(db, "attempts", proof["attempt"])
    task = get(db, "tasks", proof["task"])
    host = db.list("host_results", "dedupe_key", proof["attempt"] + ":" + proof["key"])[0]
    result = host["response"]
    if not result.get("artifact_ids") or result["artifact_ids"] != attempt["artifact_ids"]:
        return "UNVERIFIED"
    try:
        assets = [get(db, "artifacts", aid) for aid in result["artifact_ids"]]
        native_receipt.verify_revision_stamps(db, attempt, assets, host["result"]["artifacts"])
        for item in assets:
            governance.host_artifact_bytes(item, attempt, task)
    except (HTTPException, OSError):
        return "UNVERIFIED"
    return "ORIGINAL_FILES_PRESENT"


def inspect_request(db, project_id, authorization, key):
    """Read in a single SQLite snapshot; no model retry, metering write, lease, signature, or delivery."""
    with db.transaction():
        # SQLite deferred snapshot pins all reads together without taking the writer lock.
        if not db._local.db.in_transaction:
            db._local.db.execute("BEGIN")
        _, entry, approval, reserve, terminal = _context(db, project_id, authorization, key)
        proof = terminal and terminal["record"]
        if proof:
            require(proof["reservation"] == reserve and proof["approval"] == approval and
                    proof["actor"] == entry["actor"] and proof["task"] == entry["dispatch"].get("task"),
                    "terminal no longer matches the original dispatch", 403)
        effect = _effect(db, proof) if proof else "UNVERIFIED"
        return dict(request=key, task=entry["dispatch"].get("task"), actor=entry["actor"],
                    model="RETURNED" if proof else "UNKNOWN", settlement=entry["status"],
                    effect=effect, delivery=_delivery(db, proof, effect), usage=proof["usage"] if proof else None,
                    reserved=entry["reserved"])

def _observed_once(state,entry,proof,sid):
    from . import planning
    driver = native_receipt.receipt_driver(proof)
    ref, source = native_receipt.usage_refs(driver, sid, proof["turn"])
    require(driver is native_receipt.receipt_driver(require_original(state["engineering"]))
            and proof["project"] == state["project_id"] and proof["key"] == entry["key"]
            and proof["actor"] == entry["actor"] and proof["attempt"] == entry["attempt"]
            and proof["usage"]["status"] == "OBSERVED"
            and proof["provider_ref"] == fingerprint([state["project_id"], ref])
            and (driver is native_admission.CODEX or proof.get("seat") == fingerprint([entry["actor"], sid])),
            "unbound original usage source", 403)
    usage = dict(**proof["usage"], ref=ref, source_ref=source, cash_micros=0)
    require(not any(t.get("usage", {}).get("ref") == usage["ref"] for t in
                    [*state["calls"], *state["engineering"]["execution"]]), "turn already accounted", 409)
    charged = usage["input_tokens"] + usage["output_tokens"]
    require(planning.uncapped(state) or charged <= entry["reserved"], "measured turn exceeds approval", 409)
    return usage,charged


def reconcile_submit(db, team, verified, key):
    """Repair *only metering* for a proved original submission; never issue another model or host action."""
    from packages.contracts.schemas import now
    from . import native_dispatch, planning
    from .planning import delegation
    pid, authorization = team.pid, verified["authorization"]
    # Never wait for native transport I/O while holding SQLite's single writer lock.
    require(native_admission.confirmed(team), "original native team unavailable", 409)
    # A volatile cache lookup can only recover information from the same original broker/seat.
    # Do not hold a DB write lock over the pipe and never send a new model turn on cache miss.
    _, candidate, _, _, known = _context(db, pid, authorization, key)
    original = candidate["dispatch"].get("original_broker")
    if (native_admission.controller_driver(team) is native_admission.CODEX
            and candidate["status"] == "RESERVED" and not known and original
            and callable(getattr(team.client,"peek_terminal",None)) and
            callable(getattr(team.client,"receipt_origin",None)) and team.client.receipt_origin() == original):
        from .native_late_receipt import subject
        sid = participant(db,candidate["actor"])["identity"]["provider_session_id"]
        if cached := team.client.peek_terminal(sid,subject(pid,authorization,sid,candidate)):
            try:
                record_terminal(db,pid,authorization,candidate,cached,seat=sid)
            except DuplicateProvider:
                from . import native_execution
                with db.transaction():
                    locked(db)
                    current, booked, _, _, _ = _context(db,pid,authorization,key)
                    require(current["version"] == verified["version"] and booked == candidate,
                            "original booking changed during lookup",409)
                    native_dispatch.active(db,current)
                    native_execution._finish(db,pid,candidate,native_execution.duplicate_details(cached.usage))
                return {"request":key,"status":"CONFLICT","settlement":"REJECTED","charged":0}
    with db.transaction():
        locked(db)
        state, entry, _, _, terminal = _context(db, pid, authorization, key)
        require(verified["version"] == state["version"], "original checkpoint changed", 409)
        native_dispatch.active(db, state)
        if entry["status"] != "RESERVED":
            # SQLite may have committed before the run saw its in-memory wake hint.
            # A repeat may restore only that hint, and only for a proved original reconciliation.
            recovered = any(e["event_type"] == "WORKBENCH_UPDATED" and e["payload"].get("operation") == "execution"
                            and e["payload"].get("key") == key and e["payload"].get("receipt") == fingerprint(entry)
                            and e["payload"].get("recovery") in ("ORIGINAL_SUBMISSION", "ORIGINAL_CLAIM_NOT_APPLIED")
                            for e in _events_for_request(db, pid, authorization, key))
            return {"request": key, "status": "ALREADY_RECORDED", "settlement": entry["status"], "reconciled": recovered}
        if not terminal:
            return {"request": key, "status": "UNRESOLVED", "reason": "MODEL_OUTCOME_UNKNOWN",
                    "next": "CHECK_ORIGINAL_BROKER_OR_AUTHORIZED_HANDOFF", "reservation": "KEPT"}
        proof = terminal["record"]
        require(proof["actor"] == entry["actor"] and proof["reservation"] == fingerprint(entry),
                "original reservation changed", 403)
        tid, aid, actor = proof["task"], proof["attempt"], proof["actor"]
        if proof["usage"]["status"] != "OBSERVED":
            return {"request":key, "status":"UNRESOLVED", "reason":"METER_UNKNOWN", "reservation":"KEPT"}
        if (proof.get("origin") == "ORIGINAL_BROKER_AFTER_DISCONNECT" and proof["action"] == "claim"
                and tid and aid is None and entry["dispatch"].get("original_broker")):
            # For *tracked* requests the Kernel may not apply any action until its durable
            # terminal exists. If the original broker supplied the very first such receipt,
            # additionally require untouched host state. This never applies the missed claim.
            task = get(db,"tasks",tid)
            require(task["project_id"] == pid and task["status"] == "READY" and not task["attempt_ids"] and
                    state["bindings"][tid]["handoff"]["receiver"] == actor and actor in team.actors and
                    not db.list("host_work_orders","claim_key",key) and not db.list("attempts","task_id",tid),
                    "claim outcome is not independently clear", 409)
            sid = participant(db,actor)["identity"]["provider_session_id"]
            usage,charged = _observed_once(state,entry,proof,sid)
            entry.update(status="REJECTED", usage=usage, charged=charged, settled_at=now().isoformat(),
                         reason="original broker returned; confirmed original claim was not applied",
                         reply=proof["answer_digest"])
            planning.persist(db,state,"WORKBENCH_UPDATED",operation="execution",key=key,status="REJECTED",
                             receipt=fingerprint(entry),recovery="ORIGINAL_CLAIM_NOT_APPLIED")
            return {"request":key,"status":"RECONCILED_NOT_APPLIED","settlement":"REJECTED","task":tid}
        kind = delegation.assignment(state, tid).get("kind") if tid else None
        if not kind and tid and aid and proof["action"] == "submit":
            from .planning.staffing import managed_solo_stamp
            # Newly introduced one-worker boards have no specialty delegation row. A signed
            # original solo plan, not a missing kind, must identify this worker.
            stamp = managed_solo_stamp(state)
            dispatch = entry["dispatch"]
            roster = state["spec"]["executors"]
            run = state["engineering"].get("autonomy") or {}
            mode_matches = ((dispatch.get("mode") == "READY" and not run and not dispatch.get("run"))
                            or (dispatch.get("mode") == "AUTO" and run.get("id") and dispatch.get("run") == run["id"]))
            if (stamp and stamp == state["engineering"]["receipt"].get("managed_solo") and roster == [actor]
                    and not dispatch.get("batch") and dispatch.get("task") == tid and mode_matches
                    and state["bindings"].get(tid, {}).get("handoff", {}).get("receiver") == actor
                    and get(db, "tasks", tid)["charter_spec"].get("write")):
                native_dispatch.verify_approval(db, state)
                kind = "solo_worker"
        if proof["action"] != "submit" or not aid or not tid or kind not in ("worker", "mission", "solo_worker"):
            return {"request": key, "status": "UNRESOLVED", "reason": "NO_PROVED_SUBMISSION"}
        if _effect(db, proof) != "SUBMISSION_RECORDED" or _delivery(db, proof, "SUBMISSION_RECORDED") != "ORIGINAL_FILES_PRESENT":
            return {"request": key, "status": "UNRESOLVED", "reason": "UNCERTAIN_DELIVERY"}
        attempt, task = get(db, "attempts", aid), get(db, "tasks", tid)
        require(task["attempt_ids"][-1] == aid and attempt["status"] == "SUBMITTED" and not attempt["review_id"]
                and task["status"] == "UNVERIFIED" and state["bindings"][tid]["handoff"]["receiver"] == actor
                and attempt["capability_id"] == actor and actor in team.actors, "original order is no longer current", 409)
        host = db.list("host_results", "dedupe_key", f"{aid}:{key}")[0]["result"]
        if kind == "mission":
            originals = [i for i in host["artifacts"] if i["name"] == "assignment.json"]
            require(len(originals) == 1, "missing original division", 403)
            answer = dict(action="submit", summary=host["summary"], split=json.loads(originals[0]["content"]))
        else:
            parts = []
            reserved_names = {"kernel-files.json", "assignment.json", "integration-checks.json",
                              "kernel-deliveries.json", "kernel-continuation.json", "kernel-originals.json"}
            for i, item in enumerate(host["artifacts"]):
                if item["name"] in reserved_names:
                    continue
                refs = [e for e in host["evidence"] if e["artifact_index"] == i]
                require(len(refs) == 1, "ambiguous original evidence", 403)
                parts.append(native_receipt.submitted_answer_artifact(item, refs[0]["statement"]))
            answer = dict(action="submit", summary=host["summary"], artifacts=parts)
        require(fingerprint(answer) == proof["answer_digest"], "submitted bytes do not match broker answer", 403)
        sid = participant(db, actor)["identity"]["provider_session_id"]
        usage,charged = _observed_once(state,entry,proof,sid)
        entry.update(native_receipt.external_metering(native_receipt.receipt_driver(proof)))
        entry.update(status="APPLIED", usage=usage, charged=charged, settled_at=now().isoformat(),
                     action="submit", reply=proof["answer_digest"], result={"artifacts": attempt["artifact_ids"]},
                     channel=fingerprint([pid, actor, sid, key, usage["ref"], proof["answer_digest"]]))
        names = {"HOST_ATTEMPT_CLAIMED":"claim", "HOST_RESULT_SUBMITTED":"submit", "WORKBENCH_UPDATED":"start"}
        events = [(names[e["event_type"]], e) for e in native_receipt._events(db, pid)
                  if e["event_type"] in names and e["payload"].get("attempt_id") == aid and
                  (e["event_type"] != "WORKBENCH_UPDATED" or e["payload"].get("operation") == "start")]
        native_receipt._attempt(db, state, task, attempt, events, len(task["attempt_ids"]))
        planning.persist(db, state, "WORKBENCH_UPDATED", operation="execution", key=key, status="APPLIED",
                         receipt=fingerprint(entry), recovery="ORIGINAL_SUBMISSION")
        return {"request":key, "status":"RECONCILED", "settlement":"APPLIED", "task":tid, "attempt":aid}
