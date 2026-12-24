from tests.v2_kernel.test_host import client, result
from services.control_plane.store import Store


def ident(sid):
    return {"harness":"dsh","provider_session_id":sid,"agent_id":sid}


def declare(client,sid,tools=("files","text")):
    response=client.post("/api/v2/host/capabilities",json={
        "identity":ident(sid),"model":"fixture","tools":list(tools),"sessions":"SUPPORTED","subagents":"SUPPORTED",
        "cancel":"COOPERATIVE","resume":"UNVERIFIED","events":"PARTIAL","workspace":"descriptor only",
        "permission_coverage":"PARTIAL","permission_gaps":["native OS not verified"],"source_refs":["fixture"],
    })
    assert response.status_code==201,response.text
    return response.json()["capability_id"]


def plan(client,tmp_path,root_cap=None,file_scope="proof.txt",reviewer_files=False):
    pid=client.post("/api/v1/projects",json={"title":"Ordinary L1","goal":"One small artifact"}).json()["project_id"]
    body={"nodes":[
        {"key":"root","title":"Root","profile":"router","mission":"Coordinate","reason":"ownership","permissions":["text","files","review"]},
        {"key":"worker","parent":"root","title":"Worker","profile":"workflow_worker","mission":"Implement","reason":"delivery","permissions":["text","files"]},
        {"key":"review","parent":"root","title":"Reviewer","profile":"independent_reviewer","mission":"Review","reason":"independence","permissions":["text","review"] + (["files"] if reviewer_files else [])}],
        "tasks":[{"key":"task","node":"worker","title":"Deliver","description":"One text file",
                  "charter":{"read":[file_scope],"write":[file_scope],"tools":["text","files"],"harness":"dsh"}}]}
    if root_cap:body.update(root_capability_id=root_cap,dispatch_workspace=str(tmp_path.resolve()))
    resp=client.post(f"/api/v2/host/projects/{pid}/plan",json=body)
    assert resp.status_code==201,resp.text
    return pid,resp.json()["tasks"][0]


def dispatch(client,pid,tmp_path,root="root",key="next"):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-next",json={"identity":ident(root),"request_key":key,"native_workspace":str(tmp_path.resolve())})


def claim(client,task,cap,sid,key):
    return client.post(f"/api/v2/host/tasks/{task['task_id']}/claim",json={"identity":ident(sid),"capability_id":cap,"idempotency_key":key})


def test_native_dispatch_only_bound_root_exact_role_once(client,tmp_path):
    cap=declare(client,"root");other=declare(client,"other")
    pid,task=plan(client,tmp_path,cap)
    assert dispatch(client,pid,tmp_path,"other").status_code==403
    assert dispatch(client,pid,tmp_path/"wrong").status_code==403
    assert claim(client,task,other,"other","fake").status_code==403
    intent=dispatch(client,pid,tmp_path).json()
    assert intent["dispatch"] and intent["phase"]=="worker" and intent["task_id"]==task["task_id"]
    assert not dispatch(client,pid,tmp_path).json()["dispatch"]
    assert not dispatch(client,pid,tmp_path,key="another").json()["dispatch"]
    assert not Store().list("attempts")
    child=intent["child_id"];cc=declare(client,child)
    assert claim(client,task,other,"other",intent["dispatch_id"]).status_code==403
    assert claim(client,task,cc,child,intent["dispatch_id"]).status_code==403
    url=f"/api/v2/host/projects/{pid}/dispatch-observed"
    ack={"identity":ident("root"),"dispatch_id":intent["dispatch_id"],"child_id":child,"message_id":"native-message"}
    assert client.post(url,json={**ack,"child_id":"wrong"}).status_code==403
    assert client.post(url,json=ack).status_code==200
    assert client.post(url,json=ack).status_code==200
    assert client.post(url,json={**ack,"message_id":"changed"}).status_code==409
    order=claim(client,task,cc,child,intent["dispatch_id"]).json()
    assert order["identity"]==ident(child)
    assert order["charter"]["rules"]["write"]==["proof.txt"]
    saved=client.post("/api/v2/host/results",json=result(order))
    assert saved.status_code==201,saved.text
    ri=dispatch(client,pid,tmp_path,key="review").json()
    assert ri["phase"]=="reviewer" and ri["child_id"]!=child
    assert ri["review"]["artifacts"][0]["content"]==result(order)["artifacts"][0]["content"]
    assert not dispatch(client,pid,tmp_path,key="again-review").json()["dispatch"]
    review={"identity":ident(child),"idempotency_key":ri["dispatch_id"],"trace_id":"review","conclusion":"PASSED","evidence_refs":saved.json()["evidence_ids"]}
    assert client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review",json=review).status_code==403
    declare(client,ri["child_id"],("text",))
    assert client.post(url,json={**ack,"dispatch_id":ri["dispatch_id"],"child_id":ri["child_id"],"message_id":"native-review-message"}).status_code==200
    review["identity"]=ident(ri["child_id"])
    checked=client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review",json=review)
    assert checked.status_code==201,checked.text
    assert Store().get("tasks",task["task_id"])["status"]=="DONE"


def test_unbound_and_drift_do_not_start(client,tmp_path):
    cap=declare(client,"root");pid,task=plan(client,tmp_path)
    assert dispatch(client,pid,tmp_path).status_code==403
    # Legacy claims remain unchanged.
    assert claim(client,task,cap,"root","old-route").status_code==201
    pid,task=plan(client,tmp_path,cap)
    Store().update("tasks",task["task_id"],{"description":"different scope"})
    assert dispatch(client,pid,tmp_path).status_code==403


def observed(client,pid,intent):
    response=client.post(f"/api/v2/host/projects/{pid}/dispatch-observed",json={
        "identity":ident("root"),"dispatch_id":intent["dispatch_id"],"child_id":intent["child_id"],"message_id":"native"})
    assert response.status_code==200,response.text


def file_check(client,pid,intent,tmp_path,path,op="read",order=None):
    body={"identity":ident(intent["child_id"]),"dispatch_id":intent["dispatch_id"],
          "native_workspace":str(tmp_path.resolve()),"path":path,"operation":op}
    if order:body.update({k:order[k] for k in ("attempt_id","lease_id","fencing_token")})
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-file-check",json=body)


def test_one_current_file_gate_protects_descendants_and_reviewer_scope(client,tmp_path):
    root=declare(client,"root")
    pid,task=plan(client,tmp_path,root,file_scope="src",reviewer_files=True)
    worker=dispatch(client,pid,tmp_path).json()
    cap=declare(client,worker["child_id"]);observed(client,pid,worker)
    order=claim(client,task,cap,worker["child_id"],worker["dispatch_id"]).json()
    assert file_check(client,pid,worker,tmp_path,"src/output.txt","write",order).json()=={"status":"ALLOWED"}
    assert file_check(client,pid,worker,tmp_path,"src/output.txt","write",{**order,"fencing_token":"stale"}).status_code==409
    for protected in ("src/.env","src/.env.local","src/.git/config","src/.ssh/id","src/.codex/private","src/../escape"):
        assert file_check(client,pid,worker,tmp_path,protected,"write",order).status_code==403
        assert file_check(client,pid,worker,tmp_path,protected,"read",order).status_code==403
    output=client.post("/api/v2/host/results",json=result(order));assert output.status_code==201,output.text
    reviewer=dispatch(client,pid,tmp_path,key="review").json()
    declare(client,reviewer["child_id"]);observed(client,pid,reviewer)
    assert file_check(client,pid,reviewer,tmp_path,"src/output.txt").json()=={"status":"ALLOWED"}
    assert file_check(client,pid,reviewer,tmp_path,"src/.env").status_code==403
    assert file_check(client,pid,reviewer,tmp_path,"src/output.txt","write").status_code==403
    assert file_check(client,pid,reviewer,tmp_path,"outside.txt").status_code==403
    db=Store();db.update("projects",pid,{"status":"PAUSED"})
    assert file_check(client,pid,reviewer,tmp_path,"src/output.txt").status_code==409
    db.update("projects",pid,{"status":"ACTIVE"})
    assert file_check(client,pid,reviewer,tmp_path,"src/output.txt").status_code==200
    db.update("responsibility_nodes",reviewer["node_id"],{"status":"REVOKED"})
    assert file_check(client,pid,reviewer,tmp_path,"src/output.txt").status_code==403


def test_scope_drift_before_submission_cannot_write_and_replay_afterwards_is_read_only(client,tmp_path):
    root=declare(client,"root")
    for complete in (False,True):
        pid,task=plan(client,tmp_path,root)
        worker=dispatch(client,pid,tmp_path).json();cap=declare(client,worker["child_id"])
        observed(client,pid,worker)
        order=claim(client,task,cap,worker["child_id"],worker["dispatch_id"]).json()
        payload=result(order);db=Store()
        if complete:
            first=client.post("/api/v2/host/results",json=payload)
            assert first.status_code==201,first.text
        before=len(db.list("artifacts"))
        db.update("tasks",task["task_id"],{"description":"changed approved scope"})
        replay=client.post("/api/v2/host/results",json=payload)
        assert replay.status_code==(201 if complete else 403),replay.text
        if complete:assert replay.json()==first.json()
        assert len(db.list("artifacts"))==before


def test_explicit_retry_preserves_ended_attempt_and_requires_fresh_native_seat(client,tmp_path):
    pid,task=plan(client,tmp_path,declare(client,"root"))
    first=dispatch(client,pid,tmp_path).json()
    old_cap=declare(client,first["child_id"]);observed(client,pid,first)
    old=claim(client,task,old_cap,first["child_id"],first["dispatch_id"]).json()
    url=f"/api/v2/host/projects/{pid}/dispatch-next"
    def retry(key="retry",root="root",tid=task["task_id"],aid=old["attempt_id"]):
        return client.post(url,json={"identity":ident(root),"request_key":key,
            "native_workspace":str(tmp_path.resolve()),"retry_task_id":tid,"retry_attempt_id":aid})
    assert not retry().json()["dispatch"]
    assert client.post(url,json={"identity":ident("root"),"request_key":"partial",
        "native_workspace":str(tmp_path.resolve()),"retry_task_id":task["task_id"]}).status_code==400
    blocked={**result(old),"status":"BLOCKED","artifacts":[],"evidence":[]}
    saved=client.post("/api/v2/host/results",json=blocked)
    assert saved.status_code==201,saved.text
    assert not dispatch(client,pid,tmp_path,key="normal").json()["dispatch"]
    assert not retry(aid="stale").json()["dispatch"]
    assert not retry(tid="other").json()["dispatch"]
    declare(client,"other")
    assert retry(root="other").status_code==403
    fresh=retry().json()
    assert fresh["dispatch"] and fresh["phase"]=="worker" and fresh["attempt_id"]==old["attempt_id"]
    assert fresh["child_id"]!=first["child_id"] and fresh["dispatch_id"]!=first["dispatch_id"]
    assert fresh["review"] is None
    assert not retry().json()["dispatch"]
    assert not retry(key="other-key").json()["dispatch"]
    new_cap=declare(client,fresh["child_id"]);observed(client,pid,fresh)
    assert claim(client,task,old_cap,first["child_id"],fresh["dispatch_id"]).status_code==403
    new=claim(client,task,new_cap,fresh["child_id"],fresh["dispatch_id"])
    assert new.status_code==201,new.text
    new=new.json()
    assert new["attempt_id"]!=old["attempt_id"]
    assert file_check(client,pid,first,tmp_path,"proof.txt","write",old).status_code in (403,409)
    assert file_check(client,pid,fresh,tmp_path,"proof.txt","write",new).status_code==200
    assert claim(client,task,old_cap,first["child_id"],first["dispatch_id"]).status_code in (403,409)
    assert client.post("/api/v2/host/results",json=blocked).json()==saved.json()
    assert Store().get("attempts",old["attempt_id"])["status"]=="BLOCKED"
    assert Store().get("tasks",task["task_id"])["attempt_ids"]==[old["attempt_id"],new["attempt_id"]]
    assert not retry(key="stale-after-new").json()["dispatch"]
    assert client.post("/api/v2/host/results",json=result(new)).status_code==201
    review=dispatch(client,pid,tmp_path,key="review-new").json()
    assert review["review"]["attempt_id"]==new["attempt_id"]
    assert not retry(key="unreviewed",aid=new["attempt_id"]).json()["dispatch"]
    declare(client,review["child_id"],("text",));observed(client,pid,review)
    checked=client.post(f"/api/v2/host/attempts/{new['attempt_id']}/review",json={
        "identity":ident(review["child_id"]),"idempotency_key":review["dispatch_id"],"trace_id":"review",
        "conclusion":"UNVERIFIED","evidence_refs":[e["evidence_id"] for e in review["review"]["evidence"]]})
    assert checked.status_code==201,checked.text
    assert retry(key="reviewed-failure",aid=new["attempt_id"]).json()["dispatch"]


def test_recover_lost_reviewer_only_for_exact_pending_submission(client,tmp_path):
    root=declare(client,"root")
    declare(client,"other")
    for completed in (False,True):
        pid,task=plan(client,tmp_path,root,reviewer_files=True)
        worker=dispatch(client,pid,tmp_path).json();cap=declare(client,worker["child_id"]);observed(client,pid,worker)
        order=claim(client,task,cap,worker["child_id"],worker["dispatch_id"]).json()
        saved=client.post("/api/v2/host/results",json=result(order));assert saved.status_code==201
        prior=dispatch(client,pid,tmp_path,key="review").json()
        oldcap=declare(client,prior["child_id"])
        url=f"/api/v2/host/projects/{pid}/dispatch-next"
        fields={"recover_reviewer_dispatch_id":prior["dispatch_id"],"recover_reviewer_child_id":prior["child_id"],
                "recover_reviewer_attempt_id":order["attempt_id"]}
        def recover(key="recover",root_id="root",**changes):
            return client.post(url,json={"identity":ident(root_id),"request_key":key,"native_workspace":str(tmp_path.resolve()),**fields,**changes})
        assert recover().status_code==409  # not observed yet
        observed(client,pid,prior)
        assert recover(root_id="other").status_code==403
        assert recover(recover_reviewer_child_id="wrong").status_code==403
        assert recover(recover_reviewer_attempt_id="wrong").status_code==403
        assert recover(recover_reviewer_attempt_id=None).status_code==400
        review={"identity":ident(prior["child_id"]),"idempotency_key":prior["dispatch_id"],"trace_id":"review",
                "conclusion":"PASSED","evidence_refs":saved.json()["evidence_ids"]}
        review_url=f"/api/v2/host/attempts/{order['attempt_id']}/review"
        if completed:
            assert client.post(review_url,json=review).status_code==201
            assert recover().status_code==409  # accepted project is terminal
            continue
        db=Store();before=db.get("attempts",order["attempt_id"])
        fresh=recover().json()
        assert fresh["dispatch"] and fresh["phase"]=="reviewer" and fresh["attempt_id"]==order["attempt_id"]
        assert fresh["child_id"]!=prior["child_id"] and fresh["dispatch_id"]!=prior["dispatch_id"]
        assert fresh["review"]==prior["review"]
        assert db.get("attempts",order["attempt_id"])==before
        assert db.get("settings","ordinary-dsh-activation:"+prior["dispatch_id"])["status"]=="SUPERSEDED"
        assert not recover().json()["dispatch"]
        assert not recover(key="duplicate").json()["dispatch"]
        assert not dispatch(client,pid,tmp_path,key="normal-again").json()["dispatch"]
        assert client.post(f"/api/v2/host/projects/{pid}/dispatch-observed",json={
            "identity":ident("root"),"dispatch_id":prior["dispatch_id"],"child_id":prior["child_id"],"message_id":"native"}).status_code==409
        assert file_check(client,pid,prior,tmp_path,"proof.txt").status_code==403
        assert client.post(review_url,json=review).status_code==403
        newcap=declare(client,fresh["child_id"])
        observed(client,pid,fresh)
        assert claim(client,task,newcap,fresh["child_id"],fresh["dispatch_id"]).status_code==403
        assert file_check(client,pid,fresh,tmp_path,"proof.txt").status_code==200
        assert file_check(client,pid,fresh,tmp_path,"proof.txt","write").status_code==403
        review.update(identity=ident(fresh["child_id"]),idempotency_key=fresh["dispatch_id"])
        passed=client.post(review_url,json=review);assert passed.status_code==201,passed.text
        assert passed.json()["reviewer_type"]=="HOST_INDEPENDENT"
        assert db.get("tasks",task["task_id"])["attempt_ids"]==[order["attempt_id"]]
        assert db.get("tasks",task["task_id"])["status"]=="DONE"
