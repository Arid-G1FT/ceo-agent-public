"""Bounded observations only. Nothing here can settle a bill, launch an SDK or adopt a reply."""

from .host_common import fingerprint, get, locked
from .planning import require

CODES = frozenset({"PIPE_CLOSED", "STDOUT_EOF", "LOCAL_DEADLINE", "PIPE_IO", "FRAME_LIMIT", "FRAME_DECODING",
                   "FRAME_SCHEMA", "NOTIFICATION_LIMIT", "SDK_RPC_ERROR", "HOST_REPORTED_ERROR",
                   "RESPONSE_CORRELATION", "EVIDENCE_REJECTED", "ACK_CHECKPOINT_FAILED", "UNKNOWN", "HOST_ABORTED",
                   "HOST_BLOCKED", "HOST_OUTPUT_LIMIT", "HOST_INTERRUPTED", "HOST_FORKED"})
PHASES = frozenset({"PROMPT_RPC", "ACK_CHECKPOINT", "WAIT_RPC", "VALIDATE_RETURN"})
SCHEMA = "DSH_INTERRUPTION_V1"


def _number(x):
    return x if type(x) is int and 0 <= x < 2**63 else None


def observation(seat, packet, exc, phase, mid, first_seq, events, *, previously_confirmed, prior_exit):
    if phase not in PHASES:
        raise ValueError("unknown local DSH exchange phase")
    code = getattr(exc, "code", "ACK_CHECKPOINT_FAILED" if phase == "ACK_CHECKPOINT" else "UNKNOWN")
    return dict(schema=SCHEMA, failure_class=code if isinstance(code,str) and code in CODES else "UNKNOWN", phase=phase,
                session_ref=fingerprint(seat.session_id), packet_ref=fingerprint(packet),
                startup_ref=getattr(seat,"startup_receipt",None), prompt_ref=fingerprint(mid) if mid else None,
                matched_user_message=bool(mid and mid == events.user_message_id),
                prior_seq=_number(first_seq), native_seq=_number(events.last_seq), native_turn=_number(events.start_turn),
                native_completed=events.end_turn is not None, prior_zero_tool_seat=bool(previously_confirmed),
                exit_observed_before_local_close=prior_exit if type(prior_exit) is bool else None,
                fence="PROCESS_REAPED" if seat._pipe._dead and seat._pipe._proc.returncode is not None else "UNVERIFIED")


def prompt_ack(db, team, key, sid, packet, mid):
    """Record acknowledgement on the exact *already funded* service call; never a terminal."""
    from uuid import UUID
    from .dsh_native_team import DshProjectClient
    from .native_direct_meter import _row_id
    require(type(team.client) is DshProjectClient and team.client.pid == team.pid and sid in team.client.actors
            and type(mid) is str and str(UUID(mid)) == mid.lower(), "unknown DSH prompt receipt", 403)
    with db.transaction():
        locked(db)
        row = get(db, "settings", _row_id(team.pid,key))
        ref = fingerprint(mid)
        require(row["phase"] == "STARTED" and row["project_id"] == team.pid and row["key"] == key
                and row["session"] == fingerprint(sid) and row["packet"] == fingerprint(packet)
                and row["actor"] == team.client.actors[sid] and "native_prompt_ref" not in row
                and not any(r.get("native_prompt_ref") == ref or r.get("provider_ref") == "dsh:"+mid
                            for r in db.list("settings","direct_window",row["direct_window"])),
                "stale DSH prompt acknowledgement; hold kept", 409)
        db.update("settings",row["setting_id"],{"native_prompt_ref":ref},expected_version=row["version"])


def record(db, team, key, sid, packet, hook):
    """A trusted local bank exposes an observation only to the same synchronous dispatch hook."""
    from .dsh_native_team import DshProjectClient
    from .native_direct_meter import _row_id
    if type(team.client) is not DshProjectClient or team.client.pid != team.pid:
        return
    observed = team.client.interrupted_call(sid, packet, hook)
    if observed is None:
        return
    with db.transaction():
        locked(db)
        row = get(db, "settings", _row_id(team.pid,key))
        require(row["phase"] == "STARTED" and row["project_id"] == team.pid and row["key"] == key
                and row["session"] == observed["session_ref"] and row["packet"] == observed["packet_ref"]
                and row["actor"] == team.client.actors[sid] and not row.get("interruption")
                and (not row.get("native_prompt_ref") or row["native_prompt_ref"] == observed["prompt_ref"]),
                "external interruption does not match existing reservation", 409)
        proof = fingerprint([SCHEMA,team.pid,key,row["direct_window"],row["original"],observed])
        db.update("settings",row["setting_id"],{"interruption":observed,"interruption_ref":proof},expected_version=row["version"])
        db.event(team.pid,"DSH_TURN_INTERRUPTION_OBSERVED",{"key":key,"ref":proof},proof)


def inspect(db, pid, key):
    """Read-only. Pre-instrumentation and process-loss rows have NO reconstructed observation."""
    import json
    from .native_direct_meter import _row_id
    row = get(db, "settings", _row_id(pid,key))
    require(row["project_id"] == pid and row["key"] == key, "foreign external booking",403)
    obs = row.get("interruption")
    if obs is not None:
        proof = fingerprint([SCHEMA,pid,key,row["direct_window"],row["original"],obs])
        with db.connect() as conn:
            hit = conn.execute("SELECT data FROM events WHERE project_id=? AND event_id=?",(pid,proof)).fetchone()
        event = json.loads(hit["data"]) if hit else {}
        require(row["interruption_ref"] == proof and event.get("event_type") == "DSH_TURN_INTERRUPTION_OBSERVED"
                and event.get("payload") == {"key":key,"ref":proof}, "incomplete interruption record",403)
    phase=row["phase"]
    return dict(project_id=pid, key=key, kind=row["kind"], phase=phase, cost_status=row["cost_status"],
                old_outcome={"OBSERVED":"USAGE_OBSERVED","NEVER_SENT":"NEVER_SENT"}.get(phase,"UNKNOWN"),
                session_ref=row["session"], packet_ref=row["packet"], window=row["direct_window"],original=row["original"],
                prompt_ref=row.get("native_prompt_ref"),diagnostic=({**obs,"observation_ref":fingerprint(obs)}
                if obs is not None else None), automatic_replay=False)


def booking_ref(row):
    return fingerprint(["DSH_START_V1",row["project_id"],row["key"],row["kind"],row["actor"],row["session"],
                        row["direct_window"],row["packet"],row["original"],row["project_version"]])


def peek_original_usage(db, team, key):
    """No model, archive, host lookup, state update or approval: same in-memory native bank only.

    Useful if the old pipe actually returned a complete authenticated usage record but
    the caller lost its normal DB commit. No raw answer or facility to submit it late.
    """
    from . import native_admission, native_direct_meter
    from .dsh_native_team import DshProjectClient
    from .planning import participant
    bank = getattr(team,"client",None)
    if (type(bank) is not DshProjectClient or bank.pid != team.pid
            or native_admission.controller_driver(team) is not native_admission.DSH):
        return None
    row = get(db,"settings",native_direct_meter._row_id(team.pid,key))
    if (row["phase"] != "STARTED" or row["kind"] != "planning" or row["project_id"] != team.pid
            or row["key"] != key or not row.get("native_prompt_ref")):
        return None
    who = participant(db,row["actor"])["identity"]
    sid = who["provider_session_id"]
    seat = bank._seats.get(sid)
    usage = bank._latest_usage.get(sid)
    if (not usage or seat is None or who["harness"] != "dsh" or who["agent_id"] != sid
            or bank.actors.get(sid) != row["actor"] or row["session"] != fingerprint(sid)
            or usage[:4] != (booking_ref(row),row["packet"],seat.startup_receipt,row["native_prompt_ref"])):
        return None
    return dict(status="ORIGINAL_HOST_USAGE_OBSERVED", input_tokens=usage[4], output_tokens=usage[5],
                observed_steps=usage[6], cost_status="PENDING", settled=False, proposal_applied=False)


def suspended_planning(db, state):
    """Project-only display when a dead SDK prevents the usual live funding preview."""
    if not (state.get("authorization") and isinstance(state.get("pending"), str)):
        return None
    from .native_direct_meter import _row_id
    pid,key = state["project_id"],state["pending"]
    rows = db.list("settings","setting_id",_row_id(pid,key))
    if not rows or rows[0].get("phase") != "STARTED" or rows[0].get("kind") != "planning":
        return None
    receipt = inspect(db,pid,key)
    obs = receipt["diagnostic"]
    return dict(status="UNSETTLED", interruption=dict(
        phase=obs["phase"] if obs else "NO_SAVED_DIAGNOSTIC",
        failure_class=obs["failure_class"] if obs else "UNKNOWN",
        last_sequence=obs["native_seq"] if obs else None,
        provider_outcome="UNKNOWN", bill_status=receipt["cost_status"],
        action="KEEP_ORIGINAL_PENDING_NO_RETRY"))
