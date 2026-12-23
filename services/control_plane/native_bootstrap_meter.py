"""Cold-start proof only. A proposed SDK session is neither an enrolled actor nor an engineering grant."""
from datetime import datetime, timedelta, timezone
import json
import re
from fastapi import HTTPException
from packages.contracts.schemas import now
from . import meter, native_admission, native_direct_meter as external, windows_consent
from .host_common import fingerprint, get, locked, reject_secret
from .planning import require

_MODE = "ISOLATED_NATIVE_DSH_INITIAL_PROBES_V1"
_KEY = "operator:isolated-dsh-probes:"
_NOTE = ("各待核 DSH 席只可向官方 OpenAI 独立 API 发送一次固定的零工具身份探针，不得发送项目内容。"
         "现阶段这些席位还不是项目员工。只限制 Kernel 逻辑探针数与 SDK 请求输出设置；"
         "实际供应商请求、重试、输入/总 token 与外部账单没有硬上限，未知金额不算零。"
         "全部真实身份、用量及材料与下述原始规划意图一致后，可以在同一项目按所列范围开启规划；"
         "本决定不批准实施、普通付费开发轮次、修改项目文件、验收、合并或发版。")


def _intent(db, team):
    # Supplied by the service's initial-roster flow, never by a remote tool payload.
    try:
        from .native_initial import proposed_intent
    except ImportError:
        require(False, "protected initial-intent adapter unavailable", 403)
    intent = proposed_intent(db, team)
    require(isinstance(intent, dict) and type(intent.get("digest")) is str and
            re.fullmatch("[a-f0-9]{64}", intent["digest"]), "unbound initial planning intent", 403)
    return intent


def _manifest(db, team):
    require(db.backend == "sqlite" and external.is_dsh(team) and
            team.pid == getattr(team, "direct_external_project_id", None) and
            callable(getattr(team, "bootstrap_manifest", None)) and callable(getattr(team.client, "probe_metered", None)),
            "dedicated private DSH bootstrap controller required", 403)
    require(not db.list("settings", "setting_id", meter._WINDOW), "prepaid campaign cannot bootstrap direct funds",403)
    # Project registration is itself a planning_cases/SCOPING row. It is NOT an approved plan.
    case=get(db,"planning_cases",team.pid)
    require(case.get("stage")=="SCOPING" and not any(case.get(k) for k in
            ("authorization","revoked","calls","bindings","pending")) and not any(
            case.get("engineering",{}).get(k) for k in
            ("initial_roster","succession","receipt","execution","execution_link","iteration")) and
            not any(db.list(table,"project_id",team.pid) for table in ("tasks","attempts","responsibility_nodes")),
            "only the untouched registered SCOPING placeholder can fund first probes",403)
    manifest = team.bootstrap_manifest()
    project = get(db,"projects",team.pid)
    require(type(manifest) is dict and manifest.get("project_id")==team.pid and
            manifest.get("build")==team.build and manifest.get("instance")==team.instance and
            manifest.get("launch_ref")==team.launch_ref and type(manifest.get("revision")) is int and
            manifest["revision"]==case["version"] and project.get("version") and project.get("status")=="DRAFT",
            "foreign or changed startup manifest", 403)
    roles = manifest.get("roles")
    require(type(roles) is list and 2 <= len(roles) <= 32, "expected original role plan", 403)
    known=set()
    public=[]
    for r in roles:
        require(type(r) is dict and type(r.get("role")) is str and 0<len(r["role"])<=128 and
                type(r.get("sid")) is str and 0<len(r["sid"])<=192 and r["sid"] not in known and
                (r.get("provider"), r.get("model"), r.get("effort")) == external.ROUTE and
                r.get("api_origin")=="https://api.openai.com" and type(r.get("sdk_output_tokens")) is int and
                16<=r["sdk_output_tokens"]<=32768 and
                all(isinstance(r.get(k),str) and re.fullmatch("[0-9a-f]{64}",r[k]) for k in
                    ("executable","archive","overlay","startup_receipt")), "unverified private startup source", 403)
        known.add(r["sid"])
        public.append({**{k:r[k] for k in ("role","provider","model","effort","api_origin","sdk_output_tokens",
                                             "executable","archive","overlay","startup_receipt")},
                       "proposed_session":fingerprint(r["sid"])})
    return project,manifest,public


def preview(db,team,*,expires_at):
    p,m,roles=_manifest(db,team)
    end=datetime.fromisoformat(expires_at) if type(expires_at) is str else expires_at
    current=now()
    require(isinstance(end,datetime) and end.tzinfo and current<end<=current+timedelta(hours=2),
            "invalid short-lived bootstrap expiry",403)
    intent=_intent(db,team)
    value=dict(mode=_MODE,project_id=team.pid, project_version=p["version"], project_snapshot=fingerprint(p),
               revision=m["revision"], launch_ref=team.launch_ref, instance=team.instance, build=team.build,
               pending=roles,exact_planning_intent=intent,logical_probe_limit=len(roles),external_cost_status="PENDING",
               billed_micros=None,expires_at=end.astimezone(timezone.utc).isoformat(),notice=_NOTE)
    reject_secret(value)
    return {**value,"digest":fingerprint(value)}


def approve(db,team,*,expires_at,digest,consent_sha):
    shown=preview(db,team,expires_at=expires_at)
    require(digest==shown["digest"],"refresh exact initial probe terms",409)
    if db.list("settings","setting_id",_KEY+team.pid):
        require(_stamp(db,team)["terms"]==shown,"initial authority cannot be refilled",409)
        return shown
    title=f"CEO Agent · 待核席位初次付费探针及精确规划授权 · {team.pid} · {digest[:12]}"
    windows_consent._confirm(db.path,consent_sha,title,title+"\r\n"+json.dumps(shown,ensure_ascii=False,indent=2))
    with db.transaction():
        locked(db)
        require(shown==preview(db,team,expires_at=expires_at) and not db.list("settings","setting_id",_KEY+team.pid),
                "startup changed during confirmation",409)
        stamp=fingerprint([_MODE,team.pid,digest]); at=now().isoformat()
        db.insert("settings",dict(setting_id=_KEY+team.pid,terms=shown,stamp=stamp,verified_at=at,consumed=False))
        db.event(team.pid,"NATIVE_INITIAL_PROBE_WINDOW_APPROVED",dict(digest=digest,method="WINDOWS_HELLO",verified_at=at),stamp)
    return shown


def _stamp(db,team):
    rows=db.list("settings","setting_id",_KEY+team.pid)
    require(len(rows)==1,"initial owner authority absent",403)
    row=rows[0]; terms=row["terms"]
    require(not row["consumed"] and terms==preview(db,team,expires_at=terms["expires_at"]) and
            row["stamp"]==fingerprint([_MODE,team.pid,terms["digest"]]),"expired, consumed or changed startup authority",403)
    with db.connect() as con:
        r=con.execute("SELECT data FROM events WHERE event_id=? AND project_id=?",(row["stamp"],team.pid)).fetchone()
    event=json.loads(r["data"]) if r else {}
    require(event.get("event_type")=="NATIVE_INITIAL_PROBE_WINDOW_APPROVED" and event.get("payload")==
            dict(digest=terms["digest"],method="WINDOWS_HELLO",verified_at=row["verified_at"]),"original owner decision absent",403)
    return row


def probe(db,team,index):
    with db.transaction():
        locked(db)
        grant=_stamp(db,team)
        entries=grant["terms"]["pending"]
        require(type(index) is int and 0<=index<len(entries),"unknown pending seat",403)
        entry=entries[index]
        claim=fingerprint([_MODE,grant["stamp"],index])
        require(not db.list("settings","setting_id",claim) and all(r.get("phase")=="OBSERVED" for r in
                db.list("settings","bootstrap_grant",grant["stamp"])),"consumed probe or earlier outcome unavailable",409)
        db.insert("settings",dict(setting_id=claim,bootstrap_grant=grant["stamp"],index=index,
                  session=entry["proposed_session"],phase="QUEUED",billed_micros=None,cost_status="PENDING"))
    m=team.bootstrap_manifest(); sid=m["roles"][index]["sid"]
    require(fingerprint(sid)==entry["proposed_session"],"proposed seat changed",403)

    def before_send():
        with db.transaction():
            locked(db)
            fresh=_stamp(db,team); r=get(db,"settings",claim)
            require(fresh["stamp"]==grant["stamp"] and r["phase"]=="QUEUED" and r["session"]==fingerprint(sid),
                    "stale or reused startup grant",403)
            db.update("settings",claim,dict(phase="STARTED"),expected_version=r["version"])

    # The bank implements one hard-coded, zero-tools diagnostic. There is intentionally no caller prompt.
    reply=team.client.probe_metered(sid,sdk_output_tokens=entry["sdk_output_tokens"],before_send=before_send)
    driver=native_admission.controller_driver(team)
    steps=external.observed_steps(driver,sid,reply)
    from .dsh_reported_tokens import ledger
    reported=ledger(steps,getattr(reply,"reported_token_steps",()))
    ready=type(reply.answer) is dict and reply.answer.keys()=={"ready"} and reply.answer["ready"] is True
    with db.transaction():
        locked(db); r=get(db,"settings",claim)
        old=db.list("settings","bootstrap_grant",grant["stamp"])
        require(r["phase"]=="STARTED" and not any(x.get("provider_ref")==reply.usage.ref for x in old) and
                not ({fingerprint(s[0]) for s in steps}&{s[0] for x in old for s in x.get("usage_steps",[])}),
                "unattributable or duplicate startup receipt",409)
        db.update("settings",claim,dict(phase="OBSERVED" if ready else "OBSERVED_REJECTED",provider_ref=reply.usage.ref,
                  reported_usage=reported, usage_steps=[(fingerprint(s[0]),s[1],s[2]) for s in steps],
                  input_tokens=reply.usage.input_tokens,output_tokens=reply.usage.output_tokens),
                  expected_version=r["version"])
    require(ready,"invalid fixed probe answer; observed usage retained but seat not accepted",409)
    return {"index":index,"status":"OBSERVED","external_cost_status":"PENDING","billed_micros":None}


def consume_initial(db,team,*,intent_digest):
    """Only call inside the transaction that independently verifies the actual roster and opens the original plan."""
    require(getattr(db._local,"db",None) is not None,"joint original admission transaction required",409)
    locked(db); grant=_stamp(db,team)
    rows=db.list("settings","bootstrap_grant",grant["stamp"]); seats=grant["terms"]["pending"]
    manifest=team.bootstrap_manifest()
    confirm=getattr(team.client,"probe_verified",None)
    require(grant["terms"]["exact_planning_intent"]["digest"]==intent_digest and len(rows)==len(seats) and
            callable(confirm) and {r["index"] for r in rows}==set(range(len(seats))) and
            all(r.get("phase")=="OBSERVED" and r["session"]==seats[r["index"]]["proposed_session"] and
                r.get("usage_steps") and r["provider_ref"].startswith("dsh:") and
                confirm(manifest["roles"][r["index"]]["sid"],r["provider_ref"][4:]) is True for r in rows),
            "not all original probed seats and initial intent verified",403)
    db.update("settings",grant["setting_id"],dict(consumed=True),expected_version=grant["version"])
    return dict(digest=grant["terms"]["digest"],verified_at=grant["verified_at"],intent_digest=intent_digest)

def bootstrap_state(db,team):
    """Read only. Never generates an authority, reconnects, or resends an uncertain probe."""
    require(external.is_dsh(team) and getattr(team,"direct_external_project_id",None)==team.pid,
            "wrong Alpha project",403)
    records=db.list("settings","setting_id",_KEY+team.pid)
    if not records:
        return {"status":"NO_GRANT","indices":[]}
    g=records[0]; terms=g["terms"]
    require(terms["project_id"]==team.pid and terms["instance"]==team.instance and terms["build"]==team.build and
            terms["launch_ref"]==team.launch_ref, "foreign startup window",403)
    states={r["index"]:r["phase"] for r in db.list("settings","bootstrap_grant",g["stamp"])}
    indices=[dict(index=i,status=states.get(i,"UNPROBED")) for i in range(len(terms["pending"]))]
    if g.get("consumed"):
        status="CONSUMED"
    else:
        try:
            _stamp(db,team)
        except (HTTPException,ValueError,TypeError,KeyError):
            status="EXPIRED_OR_CHANGED"
        else:
            status=("HELD" if any(r["status"] in {"QUEUED","STARTED","OBSERVED_REJECTED"} for r in indices) else
                    "ALL_OBSERVED" if all(r["status"]=="OBSERVED" for r in indices) else "READY")
    return dict(status=status,digest=terms["digest"],expires_at=terms["expires_at"],indices=indices)
