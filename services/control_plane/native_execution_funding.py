"""A non-refillable execution-only generation for one verified cold Alpha handoff.

No public caller can present a funding ID, nominate a seat, sign for the owner, or dispatch.
The installed business-generation module revalidates the original handoff and retained seats.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import secrets

from packages.contracts.schemas import now
from . import meter, native_admission, native_direct_meter as direct, planning
from .host_common import fingerprint as fp, get
from .planning import delivery, participant, require

MODE = "DSH_ALPHA_EXECUTION_ONLY_V1"
_PREFIX = "operator:isolated-alpha-execution-generation:"
_EVENT = "NATIVE_EXECUTION_FUNDING_ACTIVATED"
_NOTICE = ("仅限本次列出的已审工单及独立复核，最多为所示逻辑轮次。以前未核清的调用单独保留，不续旧窗，不重发。"
           "仅设置 SDK 最大输出参数；供应商重试、输入、总 token 及外部账单无硬上限，实际金额待核。"
           "新一轮结果未知则停止，不自动补发或续费。不授权新的项目、规划、扩大写入范围或发布。")


def required(db, state):
    """A migrated DB may never fall through to the legacy project-wide window."""
    if state.get("engineering", {}).keys() & {"implementation_generation", "cold_held_original"}:
        return True
    if db.backend != "sqlite":
        return False
    with db.connect() as q:
        return q.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ceo_verified_cold_epoch'").fetchone() is not None


def _business_source(db, team, state):
    try:
        from .native_implementation_generation import source
    except ModuleNotFoundError as exc:
        if exc.name != __package__ + ".native_implementation_generation":
            raise
        require(False, "verified cold execution generation is not installed", 403)
    return source(db, team, state)


def _writer(db, terms):
    require(db.backend == "sqlite", "original SQLite writer required", 403)
    p = Path(db.path)
    stat = p.stat()
    require(p.is_absolute() and p.resolve(strict=True) == p and stat.st_nlink == 1
            and [stat.st_dev, stat.st_ino] == terms["physical"], "wrong physical execution store", 403)
    try:
        with db.connect() as q:
            epochs = q.execute("SELECT epoch, ceo_current_private_writer_v1() FROM ceo_verified_cold_epoch").fetchall()
    except sqlite3.OperationalError:
        require(False, "protected normal writer not attached", 403)
    require([tuple(e) for e in epochs] == [(terms["epoch"], terms["epoch"])], "retired or foreign writer epoch", 403)


def _source(db, team, state):
    require(required(db, state) and state["project_id"] == team.pid and team.direct_external_project_id == team.pid
            and native_admission.controller_driver(team) is native_admission.DSH and native_admission.confirmed(team)
            and not db.list("settings", "setting_id", meter._WINDOW) and not state.get("revoked")
            and state["stage"] in {"AWAITING_APPROVAL", "ACTIVE"}, "no verified execution-only source", 403)
    src = _business_source(db, team, state)
    require(src["source_digest"] == fp({k:v for k,v in src.items() if k != "source_digest"})
            and (src["project_id"], src["instance"], src["build"], src["launch_ref"]) ==
                (team.pid, team.instance, team.build, team.launch_ref)
            and (src["decision"], src["proposal"], src["scope"], src["expires_at"]) ==
                (state["decision"], state["proposal"], state["engineering"]["scope"], state["spec"]["expires_at"])
            and src["old_charge"] == "UNKNOWN", "unbound implementation generation source", 403)
    _writer(db, src)
    held = get(db, "settings", direct._row_id(team.pid, src["old_ticket"]))
    require(held["setting_id"] == src["old_funding_key"] and held["phase"] == "STARTED"
            and held["project_id"] == team.pid and held["kind"] == "planning" and held["key"] == src["old_ticket"]
            and fp(held) == src["old_funding_ref"] and held["cost_status"] == "PENDING"
            and held["billed_micros"] is None and not held.get("provider_ref"), "original unsettled receipt changed", 403)
    return src


def _seats(db, team, src):
    roles = src["roles"]
    from .native_team import role_names
    require([r["role"] for r in roles] == role_names(get(db,"planning_cases",team.pid)["spec"])
            and len({r["actor"] for r in roles}) == len({r["agent"] for r in roles}) == 4
            and list(team.actors) == [r["actor"] for r in roles], "ambiguous new-generation seat mapping", 403)
    result = []
    for r in roles:
        actor, sid = r["actor"], r["agent"]
        who = participant(db, actor)
        require(who["identity"] == dict(harness="dsh", agent_id=sid, provider_session_id=sid)
                and team.client.actors.get(sid) == actor and team.client.funding_route(sid) == direct.ROUTE
                and fp(who)==r["declaration"] and who["model"] == r["model"] == direct.ROUTE[1], "changed private DSH role/route/model", 403)
        info = team.client.control_evidence(sid)
        cap = team.client.sdk_output_limit(sid)
        keys = ("executable","archive","overlay")
        require(info.get("api_origin") == "https://api.openai.com" and info.get("model_tools") == []
                and (info.get("seat"),info.get("project")) == (sid,team.pid)
                and all(isinstance(info.get(k),str) and re.fullmatch(r"[0-9a-f]{64}",info[k]) for k in keys)
                and type(cap) is int and 16 <= cap <= 32768, "private SDK controls missing", 403)
        result.append(dict(role=r["role"],actor=actor,session=fp(sid),sdk_requested_output_max=cap,
                           profile={k:info[k] for k in keys}))
    require(len({p["sdk_requested_output_max"] for p in result}) == 1, "mixed output policy not approved", 403)
    return result


def _offer(db, team, state):
    src = _source(db, team, state)
    seats = _seats(db, team, src)
    review = get(db, "planning_records", src["review_id"])
    anchor = datetime.fromisoformat(review["created_at"])
    end = min(datetime.fromisoformat(src["expires_at"]), anchor + timedelta(hours=8))
    require(review["project_id"] == team.pid and anchor <= now() < end, "execution offer not live", 403)
    n = src["execution_budget"]["requests"]
    require(n is None or type(n) is int and n > 0, "invalid approved execution request budget", 403)
    limits = dict(logical_turns=min(96,n) if n is not None else 96, sdk_requested_output_max=seats[0]["sdk_requested_output_max"],
                  expires_at=end.astimezone(timezone.utc).isoformat())
    v = dict(mode=MODE, purpose="EXECUTION_ONLY", project_id=team.pid, generation=src["source_digest"],
             instance=team.instance, build=team.build, launch=team.launch_ref, physical=src["physical"], epoch=src["epoch"],
             original_held=src["old_funding_ref"], original_ticket=src["old_ticket"], plan=src["plan_ref"],
             proposal=src["proposal"], decision=src["decision"], plan_id=src["plan_id"], review_id=src["review_id"],
             review=src["review_ref"], scope=src["scope"],
             logical_tasks=src["logical_tasks"], seats=seats, limits=limits, route=list(direct.ROUTE),
             api_origin="https://api.openai.com", external_cost_status="PENDING", external_spend_limit=None,
             provider_request_limit=None,total_token_limit=None, notice=_NOTICE)
    return {**v, "digest":fp(v)}


def offer(db, team, state):
    require(state["stage"] == "AWAITING_APPROVAL" and state == get(db, "planning_cases",team.pid),
            "no current independent implementation proposal",403)
    terms=_offer(db, team, state)
    _held_only(db,terms)
    return terms


def _approval(db, state, terms, receipt):
    w = state["engineering"]
    require(state["stage"] == "ACTIVE" and not state.get("revoked") and state["activation"]["decision"] ==
            state["decision"] == state["approval"] == terms["decision"] and receipt == w["receipt"]
            and all(receipt.get(k) == v for k,v in dict(project_id=terms["project_id"],instance=terms["instance"],
                build=terms["build"],scope=terms["scope"],decision=terms["decision"],proposal=terms["proposal"],
                method="WINDOWS_HELLO",action="approve",generation=terms["generation"],funding_digest=terms["digest"]).items())
            and w["implementation_generation"]["source"]["source_digest"] == terms["generation"],
            "exact native implementation and funding decision not present",403)
    with db.connect() as q:
        hits=q.execute("SELECT data FROM events WHERE project_id=? AND json_extract(data,'$.event_type')='PLANNING_APPROVED' "
                       "AND json_extract(data,'$.payload.receipt')=?", (terms["project_id"],receipt["digest"])).fetchall()
    require(len(hits)==1 and json.loads(hits[0][0])["payload"].get("decision")==terms["decision"],
            "missing original native owner implementation event",403)


def _orders(db, state, terms):
    planned=terms["logical_tasks"]
    original=get(db,"planning_records",terms["plan_id"])
    require(original["project_id"]==terms["project_id"] and fp(original["answer"])==terms["plan"],
            "reviewed proposal original changed",403)
    defs=original["answer"]["plan"]["tasks"]
    require([x["key"] for x in defs]==[x["key"] for x in planned],"reviewed logical workorder order changed",403)
    defs={x["key"]:x for x in defs}
    rows=state["activation"]["tasks"]
    require(0<len(rows)==len(planned) and len({p["key"] for p in planned})==len(planned),
            "incomplete approved task/issued workorder map",403)
    ids={p["key"]:r["task_id"] for p,r in zip(planned,rows,strict=True)}
    require(len(set(ids.values()))==len(rows),"duplicate issued task",403)
    result={}
    for p in planned:
        tid=ids[p["key"]]
        t=get(db,"tasks",tid)
        definition=defs[p["key"]]
        bind=state["bindings"][tid]; h=bind["handoff"]
        require(t["project_id"]==terms["project_id"] and (t["title"],t["description"])==(definition["title"],definition["description"])
                and h["receiver"]==p["receiver"]!=p["reviewer"]
                and h["decision"]==terms["decision"] and bind["stamp"]==delivery.task_stamp(db,t,h)
                and t["dependencies"]==[ids[k] for k in p["upstream"]]
                and t["charter_spec"]==p["charter"],"issued workorder differs from approved plan/charter",403)
        result[tid]=dict(key=p["key"],receiver=p["receiver"],reviewer=p["reviewer"],stamp=bind["stamp"])
    return result


def prepare_activation(db, team, state, *, terms, owner_digest):
    """Private workbench hook after Hello, before any ordinary approval, in its locked transaction."""
    q=getattr(db._local,"db",None)
    require(q is not None and q.in_transaction and state==get(db,"planning_cases",team.pid)
            and state["stage"]=="AWAITING_APPROVAL" and not state.get("activation")
            and not state.get("approval") and not db.list("tasks","project_id",team.pid)
            and not db.list("settings","setting_id",_PREFIX+team.pid) and terms==offer(db,team,state)
            and isinstance(owner_digest,str) and re.fullmatch(r"[0-9a-f]{64}",owner_digest),
            "must begin inside the original new implementation approval transaction",403)
    nonce=secrets.token_hex(24)
    q.execute("CREATE TEMP TABLE IF NOT EXISTS ceo_execgen_consent (project TEXT PRIMARY KEY, scope TEXT, owner TEXT, nonce TEXT)")
    q.execute("INSERT INTO temp.ceo_execgen_consent VALUES (?,?,?,?)",(team.pid,terms["digest"],owner_digest,nonce))
    return (q,nonce)


def activate(db, team, state, *, terms, receipt, prepared):
    """After native owner verification + ordinary activation, inside their ONE transaction. Never prompts."""
    require(getattr(db._local,"db",None) is not None and db._local.db.in_transaction
            and state==get(db,"planning_cases",team.pid), "same owner/activation transaction required",403)
    q=db._local.db
    require(type(prepared) is tuple and len(prepared)==2 and prepared[0] is q, "expired or missing transaction challenge",403)
    tmp=q.execute("SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='ceo_execgen_consent'").fetchone()
    require(tmp is not None and q.execute("DELETE FROM temp.ceo_execgen_consent WHERE project=? AND scope=? AND owner=? AND nonce=?",
            (team.pid,terms["digest"],receipt["digest"],prepared[1])).rowcount==1,"original approval transaction ended",403)
    require(terms==_offer(db,team,state),"funding terms changed at activation",403)
    _approval(db,state,terms,receipt)
    _held_only(db, terms)
    orders=_orders(db,state,terms)
    body=dict(terms=terms,orders=orders,owner=receipt["digest"])
    stamp=fp([MODE,team.pid,body]); rid=_PREFIX+team.pid
    if db.list("settings","setting_id",rid):
        require(_archive(db,team.pid)["stamp"]==stamp,"execution generation cannot be refilled/replaced",409)
        return terms
    db.insert("settings",dict(setting_id=rid,stamp=stamp,**body))
    db.event(team.pid,_EVENT,dict(proof=stamp,scope=terms["digest"],owner=receipt["digest"]),stamp)
    return terms


def _archive(db, pid):
    r=get(db,"settings",_PREFIX+pid); t=r["terms"]
    ref=fp([MODE,pid,{k:r[k] for k in ("terms","orders","owner")}])
    with db.connect() as q:
        ev=q.execute("SELECT data FROM events WHERE project_id=? AND event_id=?",(pid,ref)).fetchone()
    e=json.loads(ev[0]) if ev else {}
    require(t["project_id"]==pid and t["mode"]==MODE and t["purpose"]=="EXECUTION_ONLY" and r["stamp"]==ref
            and t["digest"]==fp({k:v for k,v in t.items() if k!="digest"})
            and e.get("event_type")==_EVENT and e.get("payload")==dict(proof=ref,scope=t["digest"],owner=r["owner"]),
            "original execution-only funding record missing or changed",403)
    return r

def _held_only(db, terms, *, current=None):
    """No second unresolved original, startup, cold or recovered turn is silently exempted."""
    from . import native_bootstrap_meter as boot, native_planning_recovery_meter as hot
    pid=terms["project_id"]
    old=get(db,"settings",direct._row_id(pid,terms["original_ticket"]))
    require(fp(old)==terms["original_held"] and old["phase"]=="STARTED","original debt no longer matches",403)
    owners=db.list("settings","setting_id",direct._OWNER+pid)
    require(len(owners)==1 and owners[0]["terms"]["digest"]==old["direct_window"],"old signed window unavailable",403)
    from .dsh_historical_accounting import _valid_window
    try:
        _valid_window(db,pid,direct._OWNER,direct.MODE,"NATIVE_EXTERNAL_WINDOW_APPROVED",False)
    except (KeyError,ValueError,TypeError):
        require(False,"original owner authorization cannot be verified",403)
    for r in db.list("settings","project_id",pid):
        if r.get("direct_window"):
            require(r["setting_id"]==direct._row_id(pid,r["key"]) and
                    r["direct_window"] in {old["direct_window"],terms["digest"]} and
                    (r["setting_id"]==old["setting_id"] or r["setting_id"]==current or
                     r["phase"] in {"OBSERVED","NEVER_SENT"}),"unknown additional financial booking",429)
    startup=_valid_window(db,pid,boot._KEY,boot._MODE,"NATIVE_INITIAL_PROBE_WINDOW_APPROVED",True)
    if startup:
        require(all(r["phase"]=="OBSERVED" for r in db.list("settings","bootstrap_grant",startup["stamp"])),
                "original enrollment accounting incomplete",429)
    require(all(r.get("phase")=="OBSERVED" for r in db.list("settings","request.project",pid)),
            "cold enrollment/proposal/review accounting incomplete",429)
    hot.occupied_slots(db,pid,old["direct_window"])  # validation only; never moves slots into new generation


def allocation(db, team, state, key, kind, *, row=None):
    """Private server-side funding selection from the original current business ticket only."""
    require(kind=="execution" and state["stage"]=="ACTIVE","no planning or pre-approval funding",403)
    r=_archive(db,team.pid); t=r["terms"]
    require(_offer(db,team,state)==t and state["engineering"]["receipt"]["digest"]==r["owner"],
            "execution authorization or private source has changed",403)
    _approval(db,state,t,state["engineering"]["receipt"])
    _held_only(db,t,current=row and row["setting_id"])
    _rows(db,t)
    turns=[v for v in state["engineering"]["execution"] if v["key"]==key and v["status"]=="RESERVED"]
    require(len(turns)==1 and turns[0].get("task") in r["orders"],"no mapped formal workorder",403)
    entry=turns[0]; oid=entry["task"]; spec=r["orders"][oid]; task=get(db,"tasks",oid)
    from . import native_execution,workbench_roles
    order=workbench_roles._order(db,state,task)
    native_execution._task(db,state,order)
    require(entry["attempt"]==order["attempt_id"] and order["receiver"]==spec["receiver"]
            and state["bindings"][oid]["stamp"]==spec["stamp"] and
            entry["actor"]==(spec["reviewer"] if order["phase"] in {"SUBMITTED","REWORK_REQUESTED"} else spec["receiver"]),
            "wrong workorder actor, phase, lease or attempt",403)
    seal=dict(generation=t["generation"],order=oid,order_stamp=spec["stamp"],decision=t["decision"],
              attempt=entry["attempt"],phase=order["phase"],owner=r["owner"])
    if row:
        require(row.get("execution_source")==seal and row["kind"]=="execution" and row["direct_window"]==t["digest"],
                "external dispatch is not the original execution generation",409)
    return t,seal


def returned(db, team, row, sid, reply, steps):
    """Accounting can land late on the same observed source; it never revives an expired business decision."""
    from .native_dsh_interruption import booking_ref
    g=_archive(db,team.pid); t=g["terms"]; mark=row["execution_source"]; order=g["orders"].get(mark["order"])
    _writer(db,t)
    require(order and row["direct_window"]==t["digest"] and mark["generation"]==t["generation"] and
            mark["order_stamp"]==order["stamp"] and mark["owner"]==g["owner"] and row["project_id"]==team.pid and
            row.get("native_prompt_ref")==fp(reply.turn),"wrong acknowledgement, order or funding generation",409)
    seat=team.client._seats.get(sid)
    require(seat is not None and team.client.actors.get(sid)==row["actor"] and team.client.pid==team.pid and
            team.client._latest_usage.get(sid)==(booking_ref(row),row["packet"],seat.startup_receipt,fp(reply.turn),
            reply.usage.input_tokens,reply.usage.output_tokens,len(steps)), "no original private execution return",409)
    # The fresh seats have served six cold steps already. Never count a cached enrolment, proposal or review again.
    pid=team.pid; seen={fp(s[0]) for s in steps}
    from . import native_bootstrap_meter as boot
    prior=[r for r in db.list("settings","project_id",pid) if r.get("direct_window") or r.get("basis")]
    for owner in db.list("settings","setting_id",boot._KEY+pid):
        prior.extend(db.list("settings","bootstrap_grant",owner["stamp"]))
    prior.extend(db.list("settings","request.project",pid))
    require(not any(r.get("provider_ref",r.get("usage",{}).get("ref"))==reply.usage.ref
                or (r.get("mid") is not None and r["mid"]==reply.turn)
                or seen.intersection(r.get("steps",[])) or seen.intersection(s[0] for s in r.get("usage_steps",[]))
                for r in prior),"native execution source already accounted",409)
    return datetime.fromisoformat(t["limits"]["expires_at"]) <= now()

def _checkpoint(db, row, kind, *, write=False):
    """Bind immutable booking, role/attempt and native observation without recording model content."""
    from .native_dsh_interruption import booking_ref
    p=dict(booking=booking_ref(row),source=row["execution_source"],window=row["direct_window"],key=row["key"])
    if kind=="OBSERVED":
        p.update(returned=fp({k:row[k] for k in ("native_prompt_ref","provider_ref","usage_steps","reported_usage",
                  "input_tokens","output_tokens","cost_status","billed_micros","returned_after_expiry")}))
    ref=fp([MODE,kind,p]); pid=row["project_id"]; name="NATIVE_EXECUTION_GENERATION_"+kind
    if write:
        db.event(pid,name,p,ref)
        return
    with db.connect() as q:
        m=q.execute("SELECT data FROM events WHERE project_id=? AND event_id=?",(pid,ref)).fetchone()
    e=json.loads(m[0]) if m else {}
    require(e.get("event_type")==name and e.get("payload")==p,"execution financial event missing or changed",403)


def _rows(db,t):
    pid=t["project_id"]; rows=db.list("settings","direct_window",t["digest"])
    with db.connect() as q:
        events=q.execute("SELECT data FROM events WHERE project_id=? AND json_extract(data,'$.payload.window')=? "
                         "AND json_extract(data,'$.event_type') LIKE 'NATIVE_EXECUTION_GENERATION_%'",(pid,t["digest"])).fetchall()
    history={}
    for e in events:
        ev=json.loads(e[0]);history.setdefault(ev["payload"]["key"],[]).append(ev["event_type"].removeprefix("NATIVE_EXECUTION_GENERATION_"))
    require(set(history)=={r["key"] for r in rows},"missing original execution booking or ledger",403)
    phases={"QUEUED":["QUEUED"],"NEVER_SENT":["QUEUED","NEVER_SENT"],"STARTED":["QUEUED","STARTED"],
            "OBSERVED":["QUEUED","STARTED","OBSERVED"]}
    for r in rows:
        require(r["setting_id"]==direct._row_id(pid,r["key"]) and r["project_id"]==pid and
                sorted(history[r["key"]])==sorted(phases.get(r["phase"],[])),"mismatched execution ledger phases",403)
        for phase in phases[r["phase"]]:_checkpoint(db,r,phase)
    return rows


def _trace_without_window(db,pid):
    # These traces prove only that a project-specific subledger may exist. They cannot
    # attribute a provider return, restore terms, open a window, or authorize spending.
    names=[_EVENT]+["NATIVE_EXECUTION_GENERATION_"+phase for phase in ("QUEUED","STARTED","NEVER_SENT","OBSERVED")]
    with db.connect() as q:
        marks=",".join("?" for _ in names)
        if q.execute(f"SELECT 1 FROM events WHERE project_id=? AND json_extract(data,'$.event_type') IN ({marks}) LIMIT 1",
                     (pid,*names)).fetchone():
            return True
        if q.execute("SELECT 1 FROM settings WHERE json_extract(data,'$.project_id')=? "
                     "AND json_type(data,'$.execution_source') IS NOT NULL LIMIT 1",(pid,)).fetchone():
            return True
        return q.execute("SELECT 1 FROM planning_cases WHERE id=? AND json_extract(data,'$.project_id')=? AND "
                         "(json_type(data,'$.engineering.implementation_generation')='object' OR "
                         "(json_extract(data,'$.engineering.receipt.action')='approve' AND "
                         "json_type(data,'$.engineering.receipt.generation')='text' AND "
                         "json_type(data,'$.engineering.receipt.funding_digest')='text')) LIMIT 1",(pid,pid)).fetchone() is not None


def _unverified():
    return dict(status="UNVERIFIED_SUBLEDGER",scope="EXECUTION_ONLY",observed_provider_subtotal=None,
                external_cost_status="PENDING",billed_micros=None)


def readback(db,pid):
    """Historical subledger only. Never an invoice or a claim about whole-project usage."""
    from fastapi import HTTPException
    from .dsh_historical_accounting import _native_total, _valid_window
    if db.backend!="sqlite":
        return None
    if not db.list("settings","setting_id",_PREFIX+pid):
        return _unverified() if _trace_without_window(db,pid) else None
    try:
        w=_archive(db,pid);t=w["terms"]
        old=get(db,"settings",direct._row_id(pid,t["original_ticket"]))
        prior=_valid_window(db,pid,direct._OWNER,direct.MODE,"NATIVE_EXTERNAL_WINDOW_APPROVED",False)
        require(prior is not None and old["project_id"]==pid and fp(old)==t["original_held"]
                and old["direct_window"]==prior["terms"]["digest"] and old["phase"]=="STARTED","prior debt changed",403)
        held=queued=never=observed=missing=0;totals=[]
        for r in _rows(db,t):
            require(r["setting_id"]==direct._row_id(pid,r["key"]) and r["project_id"]==pid and r["cost_status"]=="PENDING"
                    and r["billed_micros"] is None and r["execution_source"]["generation"]==t["generation"]
                    and r["execution_source"]["order"] in w["orders"],"foreign execution accounting record",403)
            phase=r["phase"]
            if phase=="QUEUED":queued+=1
            elif phase=="NEVER_SENT":never+=1
            elif phase in {"STARTED","OBSERVED"}:
                if phase=="STARTED":held+=1;continue
                observed+=1;n=_native_total(r)
                if n is None:missing+=1
                else:totals.append(n)
            else:require(False,"unverified execution phase",403)
        return dict(status="VERIFIED_SUBLEDGER",scope="EXECUTION_ONLY",original_unsettled=1,new_started_unsettled=held,
                    queued_before_send=queued,never_sent=never,observed=observed,missing_provider_total=missing,
                    observed_provider_subtotal=sum(totals) if totals else None,external_cost_status="PENDING",billed_micros=None)
    except (HTTPException,KeyError,IndexError,TypeError,ValueError):
        return _unverified()
