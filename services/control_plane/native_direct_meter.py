"""Private, opt-in external-API policy for one isolated native DSH Alpha project.

Caps are LOGICAL Kernel turns, not provider requests, total tokens, or money.
No HTTP issue endpoint, invoice assertions, model calls in preflight or fallback.
"""
from datetime import datetime, timedelta, timezone
import json
import re

from packages.contracts.schemas import now
from . import meter, native_admission, native_receipt, planning, windows_consent
from .codex_session import Reply, TurnFailure, TurnNotStarted
from .host_common import fingerprint, get, locked
from .planning import participant, require

MODE = "DIRECT_EXTERNAL_PENDING"
ROUTE = ("openai-direct", "gpt-6.2-astra", "max")
_OWNER = "operator:isolated-alpha-direct:"
_ROW = "meter:isolated-alpha-direct:"
_NOTE = ("仅核准本隔离项目通过独立的 OpenAI API 账户调用 DSH；这不是 ChatGPT 订阅。"
         "轮次限额仅指 Kernel 派给宿主的逻辑轮次，SDK 会为模型请求设置所示的最大输出 token 参数，不保证供应商实际计费上限。"
         "实际供应商请求数、重试、输入及总 token 和账单金额没有 Kernel 硬上限。"
         "不确认账户余额、免费调用或发票金额；无法确认该轮用量时停止后续调用。"
         "本授权不批准项目实施、不授予写文件、验收或发布权限。")


def is_dsh(team):
    return native_admission.controller_driver(team).harness == "dsh"


def _terms(logical_turns, sdk_output_tokens, expires_at, project_expiry):
    end = datetime.fromisoformat(expires_at) if isinstance(expires_at, str) else expires_at
    current = now()
    require(type(logical_turns) is int and 1 <= logical_turns <= 256
            and type(sdk_output_tokens) is int and 16 <= sdk_output_tokens <= 32768
            and isinstance(end, datetime) and end.tzinfo is not None
            and current < end <= min(current + timedelta(hours=24), datetime.fromisoformat(project_expiry)),
            "invalid isolated Alpha logical window", 403)
    return dict(logical_turns=logical_turns, sdk_requested_output_max=sdk_output_tokens,
                expires_at=end.astimezone(timezone.utc).isoformat())


def _seats(db, team, state, cap):
    require(is_dsh(team) and db.backend == "sqlite" and getattr(team, "direct_external_project_id", None) == team.pid
            and team.pid == state["project_id"] and callable(getattr(team.client, "turn_metered", None)),
            "dedicated service-selected DSH Alpha installation required", 403)
    from .native_planning import bound_roster
    bound = bound_roster(db, team)
    require(bound["authorization"] == state["authorization"], "project grant changed", 403)
    planning.live(db, state)
    require(not db.list("settings", "setting_id", meter._WINDOW), "existing prepaid campaign cannot change terms", 403)
    people = []
    for actor in team.actors:
        who = participant(db, actor)["identity"]
        sid = who["provider_session_id"]
        require(who["harness"] == "dsh" and callable(getattr(team.client, "funding_route", None))
                and team.client.funding_route(sid) == ROUTE
                and callable(getattr(team.client, "sdk_output_limit", None))
                and team.client.sdk_output_limit(sid) == cap
                and callable(getattr(team.client, "control_evidence", None)),
                "private route or SDK output policy missing or changed", 403)
        obs = team.client.control_evidence(sid)
        require(isinstance(obs, dict) and obs.get("api_origin") == "https://api.openai.com",
                "verified official API origin required", 403)
        pins = {key: obs.get(key) for key in ("executable", "archive", "overlay")}
        require(all(type(v) is str and re.fullmatch(r"[a-f0-9]{64}", v) for v in pins.values()),
                "private host installation evidence required", 403)
        people.append({"actor": actor, "session": fingerprint(sid), "profile": pins})
    require(people, "no metered private seats", 403)
    return people


def preview(db, team, *, logical_turns, sdk_output_tokens, expires_at):
    state = get(db, "planning_cases", team.pid)
    limits = _terms(logical_turns, sdk_output_tokens, expires_at, state["spec"]["expires_at"])
    seats = _seats(db, team, state, sdk_output_tokens)
    value = dict(mode=MODE, version=1, project_id=team.pid, instance=team.instance, build=team.build,
                 authorization=state["authorization"], launch=team.launch_ref, seats=seats, limits=limits,
                 api_origin="https://api.openai.com", provider=ROUTE[0], model=ROUTE[1], reasoning=ROUTE[2], bill_to="OWNER_SELECTED_EXTERNAL_OPENAI_API",
                 provider_api_request_limit=None, total_token_limit=None, external_spend_limit=None,
                 account_balance="UNKNOWN", external_cost_status="PENDING", notice=_NOTE)
    return {**value, "digest": fingerprint(value)}


def approve(db, team, *, logical_turns, sdk_output_tokens, expires_at, digest, consent_sha):
    """Owner-side method only. A presenter's choice or an old ordinary grant is never consent."""
    args = dict(logical_turns=logical_turns, sdk_output_tokens=sdk_output_tokens, expires_at=expires_at)
    require(native_admission.confirmed(team), "admitted private seats must be live", 403)
    shown = preview(db, team, **args)
    require(shown["digest"] == digest, "refresh direct external terms", 409)
    sid = _OWNER + team.pid
    old = db.list("settings", "setting_id", sid)
    if old:
        require(old[0]["terms"] == shown, "existing Alpha window cannot be replaced or refilled", 409)
        _verified_window(db, team)
        return shown
    title = f"CEO Agent · 核对独立 OpenAI API 的逻辑轮次授权 · {team.pid} · {digest[:12]}"
    windows_consent._confirm(db.path, consent_sha, title, title + "\r\n" + _NOTE + "\r\n" +
                             json.dumps(shown, ensure_ascii=False, indent=2))
    with db.transaction():
        locked(db)
        require(not db.list("settings", "setting_id", sid) and preview(db, team, **args) == shown,
                "scope changed during approval", 409)
        stamp = fingerprint([MODE, team.pid, digest])
        db.insert("settings", dict(setting_id=sid, terms=shown, stamp=stamp))
        db.event(team.pid, "NATIVE_EXTERNAL_WINDOW_APPROVED", dict(digest=digest, method="WINDOWS_HELLO"), stamp)
    return shown


def _verified_window(db, team):
    rows = db.list("settings", "setting_id", _OWNER + team.pid)
    require(len(rows) == 1, "external Alpha funding approval absent", 403)
    row = rows[0]
    shown = row["terms"]
    limits = shown["limits"]
    fresh = preview(db, team, logical_turns=limits["logical_turns"], sdk_output_tokens=limits["sdk_requested_output_max"],
                    expires_at=limits["expires_at"])
    require(fresh == shown and row["stamp"] == fingerprint([MODE, team.pid, fresh["digest"]]),
            "foreign, expired or changed Alpha funding authority", 403)
    with db.connect() as con:
        event = con.execute("SELECT data FROM events WHERE event_id=? AND project_id=?", (row["stamp"], team.pid)).fetchone()
    event = json.loads(event["data"]) if event else {}
    require(event.get("event_type") == "NATIVE_EXTERNAL_WINDOW_APPROVED" and
            event.get("payload") == {"digest": shown["digest"], "method": "WINDOWS_HELLO"},
            "original external funding decision absent", 403)
    return shown


def _row_id(pid, key):
    return _ROW + fingerprint([MODE, pid, key])


def planning_payload(work):
    from .native_planning import packet
    require(not work.get("return_to_dot"), "this planning decision belongs to Dot; no DSH delegation", 403)
    result = packet(work)
    if isinstance(result.get("json"), str):
        result["json"] = result["json"].replace("现金为零。", "Kernel 内部不代付，外部账单未核定。")
    result["external_funding"] = "Kernel 不代付。模型使用独立的 OpenAI API；外部实际金额待核。"
    return result


def _original(db, state, actor, key, packet, kind):
    if kind == "planning":
        found = [r for r in state["calls"] if r["ticket"] == state["pending"] == key and r["actor"] == actor and not r.get("receipt")]
        require(len(found) == 1, "not the current original planning booking", 403)
        work = planning.packet(db, state, found[0])
        require(fingerprint(work) == found[0]["input_hash"] and planning_payload(work) == packet,
                "original native planning payload changed", 403)
    else:
        require(kind == "execution", "unknown turn kind", 403)
        found = [r for r in state["engineering"]["execution"]
                 if r["key"] == key and r["actor"] == actor and r["status"] == "RESERVED" and r["prompt"] == fingerprint(packet)]
        require(len(found) == 1, "not the original execution booking", 403)
        if tid := found[0].get("task"):
            from . import native_execution, workbench_roles
            order = workbench_roles._order(db, state, get(db, "tasks", tid))
            require(order["attempt_id"] == found[0]["attempt"], "attempt changed before dispatch", 403)
            native_execution._task(db, state, order)
    return fingerprint(found[0])


def reserve(db, team, actor, sid, packet, key, kind):
    """Must commit in the same transaction as Kernel booking; no provider action here."""
    require(getattr(db._local, "db", None) is not None, "joint Kernel booking required", 409)
    from . import native_execution_funding as generation
    state = get(db, "planning_cases", team.pid)
    grant, seal = (generation.allocation(db, team, state, key, kind) if generation.required(db, state)
                   else (_verified_window(db, team), None))
    original = _original(db, state, actor, key, packet, kind)
    seat = {"actor": actor, "session": fingerprint(sid)}
    require(any(all(p[k] == v for k, v in seat.items()) for p in grant["seats"]), "foreign seat for window", 403)
    rows = db.list("settings", "direct_window", grant["digest"])
    from .native_planning_recovery_meter import occupied_slots
    used_recovery = 0 if seal else occupied_slots(db, team.pid, grant["digest"])
    require(sum(r["phase"] != "NEVER_SENT" for r in rows) + used_recovery < grant["limits"]["logical_turns"]
            and all(r["phase"] in {"OBSERVED", "NEVER_SENT"} for r in rows),
            "Alpha logical window exhausted or an earlier turn is unresolved", 429)
    rid = _row_id(team.pid, key)
    require(not db.list("settings", "setting_id", rid), "duplicate original external booking", 409)
    queued = db.insert("settings", dict(setting_id=rid, direct_window=grant["digest"], project_id=team.pid, actor=actor,
              session=seat["session"], key=key, kind=kind, packet=fingerprint(packet), original=original,
              project_version=state["version"], **({"execution_source": seal} if seal else {}), phase="QUEUED", cost_status="PENDING", billed_micros=None))
    if seal:
        generation._checkpoint(db, queued, "QUEUED", write=True)


def _booked_window(db, team, row, state):
    from . import native_execution_funding as generation
    if generation.required(db, state) or "execution_source" in row:
        require("execution_source" in row, "old authority cannot send on the new writer", 403)
        return generation.allocation(db, team, state, row["key"], row["kind"], row=row)[0]
    return _verified_window(db, team)


def start_for_transport(db, team, key, sid, packet):
    """Single-use CAS on the actual durable booking, immediately before the private SDK write."""
    with db.transaction():
        locked(db)
        rid = _row_id(team.pid, key)
        row = get(db, "settings", rid)
        state = get(db, "planning_cases", team.pid)
        grant = _booked_window(db,team,row,state)
        require(row["phase"] == "QUEUED" and row["direct_window"] == grant["digest"]
                and row["session"] == fingerprint(sid) and row["packet"] == fingerprint(packet)
                and state["version"] == row["project_version"] and
                _original(db, state, row["actor"], key, packet, row["kind"]) == row["original"],
                "stale, repeated or crossed external dispatch", 409)
        started = db.update("settings", rid, {"phase": "STARTED"}, expected_version=row["version"])
        if "execution_source" in row:
            from .native_execution_funding import _checkpoint
            _checkpoint(db, started, "STARTED", write=True)
        from .native_dsh_interruption import booking_ref
        return booking_ref(row)


def observed_steps(driver, sid, reply):
    require(isinstance(reply, Reply) and native_receipt.bound_usage(driver, sid,
            reply.turn, reply.usage) and reply.usage.status == "OBSERVED", "external usage unavailable; hold kept", 409)
    steps = getattr(reply, "native_usage_steps", None)
    require(type(steps) is tuple and 0 < len(steps) <= 256 and all(type(s) is tuple and len(s) == 3 and
            type(s[0]) is str and s[0].startswith(sid + ":") and len(s[0]) <= 256 and
            len(s[0][len(sid)+1:].split(":")) == 2 and all(s[0][len(sid)+1:].split(":")) and all(type(n) is int and n >= 0 for n in s[1:]) for s in steps)
            and len({s[0] for s in steps}) == len(steps)
            and sum(s[1] for s in steps) == reply.usage.input_tokens
            and sum(s[2] for s in steps) == reply.usage.output_tokens, "incomplete external step ledger; hold kept", 409)
    return steps


def _observe(db, team, key, sid, reply):
    """If identity, step counts or completeness is uncertain, keep STARTED. Never infer cash or retries."""
    steps = observed_steps(native_admission.controller_driver(team), sid, reply)
    from .dsh_reported_tokens import ledger
    reported=ledger(steps,getattr(reply,"reported_token_steps",()))
    with db.transaction():
        locked(db)
        rid = _row_id(team.pid, key)
        row = get(db, "settings", rid)
        late = {}
        from . import native_execution_funding as generation
        if generation.required(db, get(db, "planning_cases", team.pid)):
            require("execution_source" in row, "retained historical call cannot be settled by a new generation", 403)
        if "execution_source" in row:
            from .native_execution_funding import returned
            generation._checkpoint(db,row,"STARTED")
            late = {"returned_after_expiry": returned(db, team, row, sid, reply, steps)}
        prior = db.list("settings", "direct_window", row["direct_window"])
        require(row["phase"] == "STARTED" and row["session"] == fingerprint(sid)
                and ("native_prompt_ref" not in row or row["native_prompt_ref"] == fingerprint(reply.turn))
                and not any(r.get("provider_ref") == reply.usage.ref for r in prior)
                and not ({fingerprint(s[0]) for s in steps} & {s[0] for r in prior for s in r.get("usage_steps", [])}),
                "external return not attributable once; hold kept", 409)
        recorded = db.update("settings", rid, dict(phase="OBSERVED", provider_ref=reply.usage.ref,
                  **late, reported_usage=reported, usage_steps=[(fingerprint(s[0]), s[1], s[2]) for s in steps],
                  input_tokens=reply.usage.input_tokens, output_tokens=reply.usage.output_tokens),
                  expected_version=row["version"])
        if "execution_source" in row:
            generation._checkpoint(db,recorded,"OBSERVED",write=True)


def turn(db, team, key, sid, packet):
    # Bank may not submit without this one-shot closure. Only it owns provider transport.
    row = get(db, "settings", _row_id(team.pid,key))
    grant = _booked_window(db,team,row,get(db,"planning_cases",team.pid))
    def before_send():
        before_send.booking_ref = start_for_transport(db, team, key, sid, packet)
    from . import native_dsh_interruption
    from .dsh_sdk_pipe import DshUnavailable
    def on_prompt_ack(received_sid, mid):
        require(received_sid == sid, "foreign DSH prompt acknowledgement", 403)
        native_dsh_interruption.prompt_ack(db, team, key, sid, packet, mid)
    before_send.observation_token = object()  # No prompt, DB handle, capability or grant in the stored token.
    before_send.on_prompt_ack = on_prompt_ack
    try:
        reply = team.client.turn_metered(sid, packet, sdk_output_tokens=grant["limits"]["sdk_requested_output_max"],
                                         before_send=before_send)
    except TurnNotStarted:
        with db.transaction():
            locked(db)
            row = get(db, "settings", _row_id(team.pid, key))
            # Only the service-side CAS, not a provider error message, proves it was never sent.
            require(row["phase"] == "QUEUED", "external request may have started; hold kept", 409)
            stopped = db.update("settings", row["setting_id"], {"phase": "NEVER_SENT"}, expected_version=row["version"])
            if "execution_source" in row:
                from .native_execution_funding import _checkpoint
                _checkpoint(db, stopped, "NEVER_SENT", write=True)
        raise
    except DshUnavailable:
        native_dsh_interruption.record(db, team, key, sid, packet, before_send)
        raise
    except TurnFailure:
        require(False, "external model outcome unverified; hold kept", 409)
    _observe(db, team, key, sid, reply)
    if "execution_source" in row:
        recorded = get(db, "settings", _row_id(team.pid,key))
        require(not recorded["returned_after_expiry"], "late usage recorded; no business action", 409)
        _booked_window(db,team,recorded,get(db,"planning_cases",team.pid))
    return reply
