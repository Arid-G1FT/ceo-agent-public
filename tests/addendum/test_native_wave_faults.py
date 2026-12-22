"""An outstanding native Worker call is not permission to replay it, nor a reason to stop unrelated orders."""
from services.control_plane import native_receipt
from services.control_plane.codex_session import Reply
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_native_dispatch import CLAIM, approved, board, finished, pilot, split, state, step
from tests.addendum.test_native_run import managed, run, ready


def test_a_kept_reservation_is_never_resent_while_other_original_workers_continue(managed):
    p = managed
    for lead in range(3):
        step(p, lead, CLAIM)
        step(p, lead, dict(action="submit", summary="split", split=split()))
        step(p, 12, dict(action="review", conclusion="PASSED", reason="original independent reviewer"))
    batches = []
    def many(calls):
        keys = [sid for sid, packet in calls]
        batches.append(keys)
        calls_out = []
        for index, (sid, packet) in enumerate(calls):
            if len(batches) == 1 and index == 1:
                calls_out.append((sid,None))
                continue
            action = CLAIM if len(batches) == 1 else {"action":"heartbeat"}
            turn = f"turn-{len(batches)}-{index}"
            usage = ImportedUsage(ref="codex:"+turn, status="OBSERVED", input_tokens=3, output_tokens=2,
                                  source_ref=f"codex:{sid}:{turn}")
            calls_out.append((sid, Reply(turn,action,usage)))
        return tuple(calls_out)
    p.team.client.turn_many = many
    driver = run(p)
    driver.tick()
    pending = [t for t in state(p)["engineering"]["execution"] if t["status"]=="RESERVED"]
    assert len(pending) == 1
    original = pending[0]
    driver.tick()
    assert len(batches) == 2 and len(batches[1]) == 2 and set(batches[1]) == set(batches[0])-{batches[0][1]}
    s = state(p)
    unresolved = [t for t in s["engineering"]["execution"] if t["status"]=="RESERVED"]
    assert unresolved == [original] and "charged" not in original
    continued = [t for t in s["engineering"]["execution"] if t["dispatch"].get("held")]
    assert len(continued) == 2 and all(t["dispatch"]["held"] == [original["key"]] and t["status"]=="APPLIED"
                                        and t["action"]=="heartbeat" and t["charged"]==5 for t in continued)
    native_receipt.history(p.db, s)
    from fastapi import HTTPException
    import pytest
    with pytest.raises(HTTPException):
        native_receipt.history(p.db, s, checkpoint=True)

def test_unrelated_work_never_consumes_quarantined_authority():
    from copy import deepcopy
    from services.control_plane.native_parallel import held, booking_allowed
    grant = {"approval":"ap","run":"r","mode":"AUTO","batch":"before","task":"a","original_attempt":"attempt"}
    old = {"key":"old","status":"RESERVED","actor":"worker-a","task":"a","attempt":"attempt","dispatch":grant}
    state = {"engineering":{"receipt":{"digest":"ap"}, "autonomy":{"mode":"RUNNING","id":"r"},
                             "execution":[old],"iteration":{"branches":[1]},"delegated":{"a":{"kind":"worker"}}},
             "bindings":{"a":{"handoff":{"receiver":"worker-a"}}}}
    row = {"task_id":"b"}
    next_dispatch = {**grant,"batch":"after","held":["old"],"task":"b"}
    assert held(state) == [old] and booking_allowed(state,"worker-b",row,next_dispatch,"after")
    assert not booking_allowed(state,"worker-a",row,next_dispatch,"after")
    assert not booking_allowed(state,"worker-b",{"task_id":"a"},next_dispatch,"after")
    assert not booking_allowed(state,"worker-b",row,{**next_dispatch,"held":["unrelated"]},"after")
    for field in ("approval","run","mode","batch"):
        assert not booking_allowed(state,"worker-b",row,{**next_dispatch,field:"changed"},"after")
    for modify in ("approval","run","attempt","role","actor","accounting","pause","legacy"):
        broken = deepcopy(state)
        t = broken["engineering"]["execution"][0]
        if modify in ("approval","run"):
            t["dispatch"][modify] = "changed"
        elif modify == "attempt":
            t["attempt"] = "different"
        elif modify == "role":
            broken["engineering"]["delegated"]["a"]["kind"] = "integration"
        elif modify == "actor":
            broken["bindings"]["a"]["handoff"]["receiver"] = "another-actor"
        elif modify == "accounting":
            t["status"] = "OVER_LIMIT"
        elif modify == "pause":
            broken["engineering"]["autonomy"]["mode"] = "PAUSED"
        else:
            del t["dispatch"]["batch"]
        assert held(broken) is None
        assert not booking_allowed(broken,"worker-b",row,next_dispatch,"after")
