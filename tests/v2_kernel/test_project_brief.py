from services.control_plane.project_brief import measure


def test_evidence_only_bound_orders_redaction_and_weighted_mean():
    orders = [{"task_id": k, "kind": "worker", "receiver": a} for k, a in [("a", "x"), ("b", "y")]]
    def row(key, task, actor, t1, t2, **extra):
        return dict(key=key, task=task, actor=actor, at=f"2028-03-15T10:00:{t1:02d}Z",
                    settled_at=f"2028-03-15T10:00:{t2:02d}Z", status="APPLIED", **extra)
    x=row("r1","a","x",0,10,usage={"status":"OBSERVED","input_tokens":100,"output_tokens":5, "ref":"private-ref"},prompt="private-prompt")
    y=row("r2","b","y",5,15,usage={"status":"UNAVAILABLE"}, reserved=3000)
    z=row("r3","b","x",7,9,status2="irrelevant")
    out=measure([y,x,x,z,row("other","old","third",2,8)],orders)
    assert (out["worker_peak"], out["worker_union_seconds"], out["worker_mean_active"]) == (2,15,1.333333)
    assert out["orders"]["a"]["known_input"]==100 and out["orders"]["a"]["calls"]==1
    assert out["orders"]["b"]["unknown_calls"]==2 and out["orders"]["b"]["unknown_reserve"]==3000
    assert out["unbound_calls"]==1 and "private" not in str(out)
    assert "other" not in str(out)


def test_unsettled_not_worker_time_and_invalid_intervals_unknown():
    orders=[{"task_id":"a","kind":"worker","receiver":"x"}]
    e={"key":"k","task":"a","actor":"x","at":"2028-03-15T10:00:03Z","reserved":92,"status":"RESERVED"}
    out=measure([e],orders)
    assert out["worker_peak"] is None and out["orders"]["a"]["untimed"]==1
    assert out["orders"]["a"]["known_input"] is None and out["orders"]["a"]["unknown_reserve"]==92
    out=measure([dict(e, settled_at="2028-03-15T10:00:01Z")],orders)
    assert out["worker_peak"] is None and out["orders"]["a"]["untimed"]==1


def test_duplicates_conflicting_receipts_and_touching_workers():
    orders=[{"task_id":k, "kind":"worker","receiver":k} for k in ("a","b")]
    x={"key":"0","task":"a","actor":"a","at":"2028-03-15T10:00:00Z","settled_at":"2028-03-15T10:00:03Z"}
    y=dict(x,key="1",task="b",actor="b",at=x["settled_at"],settled_at="2028-03-15T10:00:05Z")
    out=measure([x,y],orders)
    assert out["worker_peak"]==1 and out["worker_mean_active"]==1
    out=measure([x,dict(x,task="b"),y],orders)
    assert out["conflicts"]==1 and out["orders"]["a"]["calls"]==0
