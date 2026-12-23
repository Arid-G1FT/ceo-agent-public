"""Read-only replay for same-role rotations. The owner's original execution link never changes."""
from fastapi import HTTPException

from . import native_admission
from . import native_mission_recovery as missions, native_receipt, native_reconnect
from .host_common import fingerprint, get
from .planning import delivery, participant, require


def policy(state, owner, epoch):
    scope = fingerprint([state["project_id"], owner["instance"], owner["approval"], owner["correction"]["task"]])
    return dict(scope=scope, authorization=state["authorization"], epoch=epoch, mode="SAME_ROLE_ONLY",
                expires_at=state["spec"]["expires_at"])


def boundary(work):
    ledger = work["execution"]
    pending = ledger[-1]["key"] if ledger and ledger[-1]["status"] == "RESERVED" else None
    return dict(turns=len(ledger), pending=pending)


def stop_digest(state, record=None):
    work = state["engineering"]
    at = boundary(work) if record is None else record
    return fingerprint(["stop_temporary", state["project_id"], work["execution_link"]["digest"],
                        native_reconnect.current(state)["digest"], at["turns"], at["pending"]])


def _without_last(state):
    work = state["engineering"]
    *links, last = work["seat_links"]
    bindings = {**state["bindings"], **last["prior_bindings"]}
    delegated = {k: bindings[k]["handoff"]["delegation"] for k in work["delegated"]}
    return dict(state, bindings=bindings, engineering=dict(work, delegated=delegated, seat_links=links))


def as_assigned(state, tid):
    """Verify a completed job under its actual author, even if other duties moved later."""
    while links := state["engineering"].get("seat_links"):
        if tid in links[-1]["prior_bindings"]:
            break
        state = _without_last(state)
    return state


def remap(db, state, actors, moved):
    old = native_reconnect.current(state)
    seats = dict(zip(old["actors"], actors, strict=True))
    bindings = dict(state["bindings"])
    for tid in moved:
        original = bindings[tid]["handoff"]
        info = original["delegation"]
        handoff = dict(original, receiver=seats[original["receiver"]],
                       delegation=dict(info, manager=seats[info["manager"]]))
        bindings[tid] = dict(handoff=handoff, stamp=delivery.task_stamp(db, get(db, "tasks", tid), handoff))
    return bindings


def roles(db, previous, actors, *, driver=native_admission.CODEX):
    driver = native_admission.installed(driver)
    def rights(person):
        return {k: v for k, v in person.items() if k not in ("identity", "source_refs")}

    result = []
    for role, old, key in zip(previous["roles"], previous["actors"], actors, strict=True):
        original, person = participant(db, old), participant(db, key)
        identity = person["identity"]
        require(role["actor"] == old and role["declaration"] == fingerprint(original)
                and identity["harness"] == original["identity"]["harness"] == driver.harness
                and rights(person) == rights(original),
                "seat model, controls or permissions changed", 403)
        result.append(dict(role=role["role"], agent=identity["agent_id"], actor=key, previous=old,
                           model=person["model"], declaration=fingerprint(person)))
    return result


def _sessions(db, actors):
    return {participant(db, actor)["identity"]["provider_session_id"] for actor in actors}


def verify_completed(db, state, newly_frozen, timeline):
    """A terminal flag alone cannot prove a post-correction acceptance."""
    work = state["engineering"]
    corrected = work["execution_link"]["correction"]["task"]
    for tid in newly_frozen:
        task = get(db, "tasks", tid)
        ids = task["attempt_ids"]
        prior = work["correction_history"]["task"]["attempt_ids"] if tid == corrected else []
        require(task["status"] == "DONE" and ids[:len(prior)] == prior and ids[len(prior):],
                "missing new acceptance", 403)
        for index, aid in enumerate(ids[len(prior):], len(prior) + 1):
            reviewer = native_receipt.execution_channel(work, tid, attempt_id=aid)["actors"][-1]
            require(aid in timeline and get(db, "attempts", aid).get("review_id"), "missing new review", 403)
            native_receipt.reviewed_attempt(db, state, task, aid, timeline[aid], index, reviewer,
                                            accepted=index == len(ids))


def _replay(db, state):
    work = state["engineering"]
    grant = work["execution_link"]
    policy_record = grant["temporary"]
    require(grant.get("correction") and grant["method"] == "WINDOWS_HELLO" and policy_record["epoch"]
            and policy_record == policy(state, grant, policy_record["epoch"])
            and grant["approval"] == work["receipt"]["digest"], "wrong temporary approval", 403)
    timeline = native_receipt.history(db, state)
    steps = []
    while state["engineering"].get("seat_links"):
        steps.append(state)
        state = _without_last(state)
    previous = native_reconnect._validate_chain(db, state, timeline=timeline)
    if stopped := work.get("seat_stop"):
        require(stopped["method"] == "WINDOWS_HELLO"
                and stopped["digest"] == stop_digest(steps[0] if steps else state, stopped), "changed seat revocation", 403)
    if not steps:
        return previous
    prior = work["development_history"]["prior_stage"]["development_history"]
    sources = [work["succession"], work["development_history"]["link"], prior["link"],
               work["acceptance_history"]["link"], work["correction_history"]["link"], grant]
    if history := work.get("dispatch_history"):
        sources.append(history["link"] or work["succession"])
    used = _sessions(db, {a for source in sources for a in source["actors"]})
    eligible = state["bindings"].keys() - set(grant["frozen"])
    for after in reversed(steps):
        link = native_reconnect.current(after)
        actors, moved = link["actors"], link["prior_bindings"]
        fresh = _sessions(db, actors[1:])
        require(link["digest"] == fingerprint({k: v for k, v in link.items() if k != "digest"})
                and link["method"] == "DELEGATED_SAME_ROLE" and link["previous"] == previous["digest"]
                and link["grant"] == grant["digest"] and link["mission_recovery"] and not link["expired"]
                and all(link[k] == grant[k] for k in ("project_id", "instance", "build", "desktop"))
                and actors[0] == grant["actors"][0] and len(actors) == len(fresh) + 1 and fresh.isdisjoint(used)
                and link["roles"] == roles(db, previous, actors, driver=native_admission.recorded_driver(link))
                and link["replacement"] == fingerprint(missions.execution_roles(state["spec"], actors))
                and moved and moved.keys() <= eligible
                and remap(db, state, actors, moved) == after["bindings"], "invalid same-role assignment", 403)
        verify_completed(db, state, eligible - moved.keys(), timeline)
        missions.verify_controls(db, after, link)
        used.update(fresh)
        state, previous, eligible = after, link, moved.keys()
    require(work["delegated"] == {k: state["bindings"][k]["handoff"]["delegation"] for k in work["delegated"]},
            "changed delegated roles", 403)
    return previous


def validate(db, state):
    try:
        return _replay(db, state)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise HTTPException(403, "incomplete same-role checkpoint") from None
