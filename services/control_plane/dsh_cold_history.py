"""Source-only readback of the old isolated DSH project; never settles debt or grants a new seat."""
from . import native_bootstrap_meter as bootstrap, native_direct_meter as money, planning
from .dsh_cold_scope import check, dedicated,original_tables
from .host_common import fingerprint,get
from .native_original_binding import require_original
from .native_receipt import _events
from services.coordinator.core import require_local


def _signed(db,pid,rows,key,mode,kind):
    original=get(db,"settings",key+pid);terms=original["terms"];digest=terms["digest"]
    check(terms["project_id"]==pid and terms["mode"]==mode and digest==fingerprint(
        {k:v for k,v in terms.items() if k!="digest"}),"original window terms changed")
    stamp=fingerprint([mode,pid,digest]); data=dict(digest=digest,method="WINDOWS_HELLO")
    if key==bootstrap._KEY:data["verified_at"]=original["verified_at"]
    check(original["stamp"]==stamp and [(e["event_type"],e["payload"]) for e in rows if e['event_id']==stamp]
          ==[(kind,data)],"source has no matching original owner event")
    return original


def snapshot(db,pid,*,ticket):
    with db.transaction():
        q=db._local.db
        if not q.in_transaction:q.execute("BEGIN")
        from .dsh_cold_intent import PrivateStore
        epoch=db.source.epoch if type(db) is PrivateStore and db.source._active else None
        dedicated(q,pid,original_tables(),sealed=epoch)
        require_local(db,pid)
        s=get(db,"planning_cases",pid);p=get(db,"projects",pid);eng=s["engineering"]
        r=require_original(eng);events=list(_events(db,pid))
        check(s["pending"]==ticket and s["stage"]=="PROPOSE" and p["status"]=="DRAFT" and not s["revoked"] and
              s["input"]==planning.project_input(p) and not s["bindings"] and not any(eng.get(k) for k in
              ("iteration","execution","execution_link","seat_links","receipt","dot")) and r["kind"]=="INITIAL" and
              r["planning_only"] and r["project_id"]==pid and s["authorization"]==planning.engineering_grant(s),
              "not the original pre-implementation planning case")
        before=_signed(db,pid,events,bootstrap._KEY,bootstrap._MODE,"NATIVE_INITIAL_PROBE_WINDOW_APPROVED")
        window=_signed(db,pid,events,money._OWNER,money.MODE,"NATIVE_EXTERNAL_WINDOW_APPROVED")
        orig=before["terms"]; cur=window["terms"]
        check(before["consumed"] is True and orig["exact_planning_intent"]["digest"]==r["intent_digest"]
              and orig["digest"]==r["owner_bootstrap_digest"] and cur["authorization"]==s["authorization"] and
              cur["launch"]==r["launch_ref"] and (cur["instance"],cur["build"])==(r["instance"],r["build"]),
              "different original consent or role chain")
        calls=s["calls"];check([x["kind"] for x in calls]==["BASELINE","TRIAGE","PROPOSE"] and
                    [x["role"] for x in orig["pending"]]==["lead","manager","worker","reviewer"] and
                    [x["actor"] for x in r["roles"]]==[s["spec"]["lead"],*s["spec"]["executors"],s["spec"]["reviewer"]] and
                    calls[-1]["ticket"]==ticket and "receipt" not in calls[-1],"expected one unresolved original proposal")
        people={x["actor"]:x for x in r["roles"]}; accepted=[]; prior=[]
        for i,call in enumerate(calls):
            rid=call["ticket"];actor=call["actor"];sid=people[actor]["agent"]
            m=get(db,"settings",money._row_id(pid,rid));prior.append(fingerprint(m))
            check((m["project_id"],m["direct_window"],m["key"],m["actor"],m["session"],m["kind"])==
                  (pid,cur["digest"],rid,actor,fingerprint(sid),"planning") and m.get("billed_micros") is None,
                  "crossed original native booking")
            if i==2:
                check(m["phase"]=="STARTED" and not any(key in m for key in ("provider_ref","input_tokens","output_tokens")) and
                      not db.list("planning_records","record_id",rid) and m["original"]==fingerprint(call) and
                      s["budget"]["reserved"]==call["reserved_tokens"],"cannot establish original unresolved debt")
                pkt=planning.packet(db,s,call)
                check(call["input_hash"]==fingerprint(pkt) and m["packet"]==fingerprint(money.planning_payload(pkt)),
                      "original booked packet changed")
                continue
            answer=planning.original(db,s,rid);u=call["usage"];mid=u["ref"].removeprefix("dsh:")
            # The old settle() fingerprints the submitted JSON before schema-default expansion;
            # only these two exact source schemas are eligible, with one optional TRIAGE default.
            variants=[answer]
            if call["kind"]=="TRIAGE" and answer.get("critical") is False:
                variants.append({k:v for k,v in answer.items() if k!="critical"})
            check(call["receipt"]["accepted"] and call.get("settled_at") and call["digest"] in {
                fingerprint([actor,rid,u,False,v]) for v in variants} and u["status"]=="OBSERVED" and u["source_ref"]==f"dsh:{sid}:{mid}" and
                m["phase"]=="OBSERVED" and u["ref"]==m["provider_ref"] and m["usage_steps"] and
                m["input_tokens"]==sum(x[1] for x in m["usage_steps"])==u["input_tokens"] and
                m["output_tokens"]==sum(x[2] for x in m["usage_steps"])==u["output_tokens"],
                "unverified earlier original or usage")
            accepted.append(dict(kind=call["kind"],ticket=rid,actor=actor,answer_ref=fingerprint(answer),source_ref=fingerprint(u)))
        check(len({x["ticket"] for x in calls})==3 and len({x["agent"] for x in people.values()})==4,
              "duplicate source seat or ticket")
        out=dict(project=pid,stage="PROPOSE",revision=s["version"],original_ticket=ticket,old_charge="UNKNOWN",
                 original_source=fingerprint([p,s,orig,cur,prior]),accepted=accepted,original_roles=r["roles"],
                 old_instance=r["instance"],old_build=r["build"],planning_scope=eng["scope"],
                 old_booking=prior[-1],can_resume=False,can_charge=False)
        return {**out,"digest":fingerprint(out)}
