import pytest
from fastapi import HTTPException
from services.control_plane import governance
from pathlib import Path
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


def plan(client,tmp_path,root_cap=None,file_scope="proof.txt",reviewer_files=False,qa_graph=False,extra_consumer=False):
    pid=client.post("/api/v1/projects",json={"title":"Ordinary L1","goal":"One small artifact"}).json()["project_id"]
    body={"nodes":[
        {"key":"root","title":"Root","profile":"router","mission":"Coordinate","reason":"ownership","permissions":["text","files","review"]},
        {"key":"worker","parent":"root","title":"Worker","profile":"workflow_worker","mission":"Implement","reason":"delivery","permissions":["text","files"]},
        {"key":"review","parent":"root","title":"Reviewer","profile":"independent_reviewer","mission":"Review","reason":"independence","permissions":["text","review"] + (["files"] if reviewer_files else [])}],
        "tasks":[{"key":"task","node":"worker","title":"Deliver","description":"One text file",
                  "charter":{"read":[file_scope],"write":[file_scope],"tools":["text","files"],"harness":"dsh"}}]}
    if qa_graph:
        body["nodes"].append({"key":"qa","parent":"root","title":"QA","profile":"workflow_worker","mission":"Validate","reason":"acceptance","permissions":["text","files"]})
        body["tasks"].append({"key":"qa-task","node":"qa","title":"QA","description":"Validate integration","dependencies":["task"],
            "charter":{"read":["proof.txt"],"write":["qa.txt"],"tools":["text","files"],"harness":"dsh"}})
        if extra_consumer:
            body["tasks"].append({"key":"other-task","node":"qa","title":"Other","description":"Other consumer","dependencies":["task"],
                "charter":{"read":["proof.txt"],"write":["other.txt"],"tools":["text","files"],"harness":"dsh"}})
    if root_cap:body.update(root_capability_id=root_cap,dispatch_workspace=str(tmp_path.resolve()))
    resp=client.post(f"/api/v2/host/projects/{pid}/plan",json=body)
    assert resp.status_code==201,resp.text
    return pid,resp.json()["tasks"][0]


def dispatch(client,pid,tmp_path,root="root",key="next"):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-next",json={"identity":ident(root),"request_key":key,"native_workspace":str(tmp_path.resolve())})


def claim(client,task,cap,sid,key):
    return client.post(f"/api/v2/host/tasks/{task['task_id']}/claim",json={"identity":ident(sid),"capability_id":cap,"idempotency_key":key})


@pytest.mark.parametrize(("fault","hint"),[
    ("api_names","text"), ("path_labels","text"), ("missing_workspace","dispatch_workspace"),
    ("missing_files","files"), ("missing_review","independent_reviewer"),
    ("double_review","reviewer"), ("unsafe_review","read-only"),
    ("review_task","worker"), ("root_task","worker"), ("managed","ordinary"),
    ("later_task","text"),
])
def test_invalid_ordinary_binding_keeps_the_project_editable(client,tmp_path,fault,hint):
    pid=client.post("/api/v1/projects",json={"title":"First kickoff","goal":"Local check"}).json()["project_id"]
    url=f"/api/v2/host/projects/{pid}/plan"
    cap=declare(client,"root")
    root={"key":"lead","profile":"router","title":"Lead","mission":"Coordinate","reason":"Plan",
          "permissions":["text","files","review"]}
    worker={**root,"key":"make","parent":"lead","profile":"workflow_worker","permissions":["text","files"]}
    review={**root,"key":"check","parent":"lead","profile":"independent_reviewer","permissions":["text","review"]}
    task={"key":"draft","node":"make","title":"Draft","description":"Prepare one note"}
    good={"nodes":[root,worker,review],"tasks":[task],"root_capability_id":cap}
    bad={**good}
    file_task={**task,"charter":{"read":["materials"],"write":["deliveries"],"network":"deny"}}
    if fault=="api_names":
        bad["root_capability_id"]=declare(client,"names",["ceo_agent_host","ceo_agent_tasks"])
    elif fault=="path_labels":
        names=["read:materials","write:deliveries"]
        bad["nodes"]=[{**root,"permissions":root["permissions"]+names},{**worker,"permissions":names},review]
    elif fault=="missing_workspace":
        bad["tasks"]=[file_task]
    elif fault=="missing_files":
        bad["dispatch_workspace"]=str(tmp_path.resolve())
        bad["tasks"]=[{**file_task,"charter":{**file_task["charter"],"tools":["text"]}}]
    elif fault=="missing_review":
        bad["nodes"]=[root,worker]
    elif fault=="double_review":
        bad["nodes"]=[root,worker,review,{**review,"key":"also-check"}]
    elif fault=="unsafe_review":
        bad["nodes"]=[{**root,"permissions":root["permissions"]+["write"]},worker,
                      {**review,"permissions":["text","review","write"]}]
    elif fault in ("review_task","root_task"):
        bad["tasks"]=[{**task,"node":"check" if fault=="review_task" else "lead"}]
    elif fault=="managed":
        bad["tasks"]=[{**task,"charter":{"network":"host_policy"}}]
    elif fault=="later_task":
        bad["tasks"]=[task,{**task,"key":"second","dependencies":["draft"],"charter":{"tools":["files"]}}]
    response=client.post(url,json=bad)
    assert response.status_code in (403,409,422),response.text
    assert hint in response.json()["detail"]
    db=Store()
    assert db.get("projects",pid)["status"]=="DRAFT"
    assert not db.list("tasks") and not db.list("responsibility_nodes") and not db.list("responsibility_contracts")
    assert not db.list("settings","setting_id","ordinary-dsh-dispatch:"+pid)
    assert client.get(f"/api/v2/host/projects/{pid}/kickoff-report").status_code==404
    assert client.post(url,json=good).status_code==201
    selected=dispatch(client,pid,tmp_path).json()
    assert selected.get("dispatch") and selected["phase"]=="worker"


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


def reviewer_pair(client):
    pid=client.post("/api/v1/projects",json={"title":"Workshop","goal":"Write two public notes"}).json()["project_id"]
    lead={"key":"lead","profile":"router","title":"Lead","mission":"Coordinate","reason":"Plan",
          "permissions":["text","review"]}
    worker={**lead,"key":"first","parent":"lead","profile":"workflow_worker","permissions":["text"]}
    review={**lead,"key":"A","parent":"lead","title":"Review <desk>","profile":"independent_reviewer"}
    body={"nodes":[lead,worker,{**worker,"key":"second"},review,{**review,"key":"B&1"}],
          "tasks":[{"key":"one","node":"first","title":"Intro","description":"Introduce","reviewer":"B&1"},
                   {"key":"two","node":"second","title":"Closing","description":"Summarize","reviewer":"A"}],
          "root_capability_id":declare(client,"root")}
    return pid,body


def test_task_reviewer_follows_each_note_and_same_seat_recovery(client,tmp_path):
    pid,body=reviewer_pair(client)
    url=f"/api/v2/host/projects/{pid}"
    saved=client.post(url+"/plan",json=body)
    assert saved.status_code==201,saved.text
    plan=saved.json()
    a,b=[n["node_id"] for n in plan["nodes"][-2:]]
    assert [t["reviewer_node_id"] for t in plan["tasks"]]==[b,a]
    report=client.get(url+"/kickoff-report").text
    intro,closing=report.split(" · Intro</strong>")[1].split(" · Closing</strong>")
    assert "独立复核：Review &lt;desk&gt; · B&amp;1" in intro
    assert "独立复核：Review &lt;desk&gt; · A" in closing
    tasks={t["task_id"]:t for t in plan["tasks"]}
    workers=[dispatch(client,pid,tmp_path,key=f"work{i}").json() for i in range(2)]
    proofs={}
    for w in workers:
        observed(client,pid,w)
        cap=declare(client,w["child_id"],("text",))
        task=tasks[w["task_id"]]
        order=claim(client,task,cap,w["child_id"],w["dispatch_id"]).json()
        data={**result(order),"idempotency_key":task["title"]}
        data["artifacts"][0]["content"]=task["title"]
        receipt=client.post("/api/v2/host/results",json=data)
        assert receipt.status_code==201,receipt.text
        proofs[w["task_id"]]=receipt.json()["evidence_ids"]
    seats=[dispatch(client,pid,tmp_path,key=f"check{i}").json() for i in range(2)]
    for seat in seats:
        observed(client,pid,seat)
        declare(client,seat["child_id"],("text",))
        task=tasks[seat["task_id"]]
        assert seat["node_id"]==task["reviewer_node_id"]
        assert [a["content"] for a in seat["review"]["artifacts"]]==[task["title"]]
        assert [e["evidence_id"] for e in seat["review"]["evidence"]]==proofs[seat["task_id"]]
    assert {s["node_id"] for s in seats}=={a,b}
    prior=seats[0]
    fresh=client.post(url+"/dispatch-next",json={"identity":ident("root"),"request_key":"replace",
        "native_workspace":str(tmp_path.resolve()),"recover_reviewer_dispatch_id":prior["dispatch_id"],
        "recover_reviewer_child_id":prior["child_id"],"recover_reviewer_attempt_id":prior["attempt_id"]}).json()
    assert fresh["child_id"]!=prior["child_id"]
    assert all(fresh[k]==prior[k] for k in ("task_id","node_id","contract_id","review"))
    declare(client,fresh["child_id"],("text",))
    observed(client,pid,fresh)
    seats[0]=fresh
    for i,seat in enumerate(seats):
        route=f"/api/v2/host/attempts/{seat['attempt_id']}/review"
        review={"identity":ident(seats[1-i]["child_id"]),"idempotency_key":seat["dispatch_id"],"trace_id":"verify",
                "conclusion":"PASSED","evidence_refs":proofs[seat["task_id"]]}
        assert client.post(route,json=review).status_code==403
        review["identity"]=ident(seat["child_id"])
        assert client.post(route,json=review).status_code==201
        assert Store().get("tasks",seat["task_id"])["status"]=="DONE"


@pytest.mark.parametrize("fault",["unknown","worker","unbound","sibling_group","skip_nearer","unreadable","write"])
def test_task_reviewer_rejects_wrong_seat_without_partial_plan(client,fault):
    pid,body=reviewer_pair(client)
    url=f"/api/v2/host/projects/{pid}"
    nodes=body["nodes"]
    if fault=="unknown":body["tasks"][1]["reviewer"]="not-on-team"
    elif fault=="worker":body["tasks"][1]["reviewer"]="second"
    elif fault=="unbound":del body["root_capability_id"]
    elif fault in ("sibling_group","skip_nearer"):
        nodes.append({**nodes[0],"key":"group","parent":"lead"})
        if fault=="sibling_group":nodes[3]["parent"]="group"
        else:
            nodes[2]["parent"]="group"
            nodes.append({**nodes[3],"key":"near","parent":"group"})
    elif fault=="write":
        nodes[0]["permissions"]=["text","review","write"]
        nodes[3]["permissions"]=["text","review","write"]
    else:nodes[3]["permissions"]=["review"]
    rejected=client.post(url+"/plan",json=body)
    assert rejected.status_code==(403 if fault in ("write","unreadable") else 422)
    assert "reviewer" in rejected.json()["detail"] and "not-on-team" not in rejected.text
    db=Store()
    assert db.get("projects",pid)["status"]=="DRAFT" and not db.list("tasks")
    assert not db.list("responsibility_nodes") and not db.list("responsibility_contracts")
    assert client.get(url+"/kickoff-report").status_code==404


def test_task_reviewer_is_bound_to_approved_plan(client,tmp_path):
    from services.control_plane import host, kickoff_report
    from services.control_plane.host import fingerprint
    pid,body=reviewer_pair(client)
    with pytest.raises(ValueError):
        host.PlanProposal.model_validate(body)  # protected planning keeps the old schema
    first=client.post(f"/api/v2/host/projects/{pid}/plan",json=body).json()
    db=Store()
    body["tasks"][0]["reviewer"]="A"
    changed=kickoff_report.snapshot(db.get("projects",pid),host.HostPlanRequest.model_validate(body))
    assert fingerprint(changed)!=first["kickoff_report"]["revision"]
    task=first["tasks"][0]
    db.update("tasks",task["task_id"],{"reviewer_node_id":first["tasks"][1]["reviewer_node_id"]})
    assert dispatch(client,pid,tmp_path).status_code==403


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


@pytest.mark.parametrize("scope_changed", [False, True])
def test_ordinary_revision_read_and_review_follow_authorized_seat(client,tmp_path,scope_changed):
    pid,source=plan(client,tmp_path,declare(client,"root"),qa_graph=True)
    db=Store()
    def activate(key,worker=True):
        seat=dispatch(client,pid,tmp_path,key=key).json()
        cap=declare(client,seat["child_id"],("files","text") if worker else ("text",))
        observed(client,pid,seat)
        if not worker:
            return seat
        order=claim(client,seat,cap,seat["child_id"],seat["dispatch_id"])
        assert order.status_code==201,order.text
        return order.json()

    one=activate("source")
    saved=client.post("/api/v2/host/results",json=result(one)).json()
    parent=saved["artifact_ids"][0]
    prior=activate("inspect",False)
    accepted=client.post(f"/api/v2/host/attempts/{one['attempt_id']}/review",json={
        "identity":ident(prior["child_id"]),"idempotency_key":prior["dispatch_id"],"trace_id":"review",
        "conclusion":"PASSED","evidence_refs":saved["evidence_ids"]})
    assert accepted.status_code==201
    two=activate("revise")
    assert [a["artifact_id"] for a in two["upstream_artifacts"]]==[parent]
    url=f"/api/v2/host/attempts/{two['attempt_id']}/consume"
    read={k:two[k] for k in ("identity","lease_id","fencing_token")}
    read["artifact_id"]=parent
    if scope_changed:
        db.update("tasks",two["task_id"],{"description":"changed after claim"})
        assert client.post(url,json=read).status_code==403
        assert not db.get("host_work_orders",two["attempt_id"]).get("inputs")
        return

    assert client.post(url,json={**read,"identity":ident("root")}).status_code==403
    receipt=client.post(url,json=read)
    assert receipt.status_code==200 and receipt.json()["content"]==result(one)["artifacts"][0]["content"]
    assert receipt.json()["review_id"]==accepted.json()["review_id"]
    revised=result(two)
    revised["artifacts"][0].update(content="更正说明，仍需人工抽验。",supersedes=parent)
    output=client.post("/api/v2/host/results",json=revised)
    assert output.status_code==201,output.text
    assert client.post(url,json=read).status_code==409
    check=activate("inspect-revision",False)
    recovered=client.post(f"/api/v2/host/projects/{pid}/dispatch-next",json={
        "identity":ident("root"),"request_key":"restore","native_workspace":str(tmp_path.resolve()),
        "recover_reviewer_dispatch_id":check["dispatch_id"],"recover_reviewer_child_id":check["child_id"],
        "recover_reviewer_attempt_id":two["attempt_id"]}).json()
    assert recovered["review"]==check["review"] and recovered["child_id"]!=check["child_id"]
    items=check["review"]["artifacts"]
    assert len(items)==1 and items[0]["artifact_id"]==output.json()["artifact_ids"][0]
    assert items[0]["content"]==revised["artifacts"][0]["content"]
    assert items[0]["version"]=="2" and items[0]["supersedes"]==items[0]["logical_artifact_id"]==parent
    assert not {"storage_path","host_identity"}.intersection(items[0])
    rows=client.get(f"/api/v1/projects/{pid}/tasks?with_delivery=true").json()
    for row,order,artifact in ((source,one,parent),({"task_id":two["task_id"]},two,items[0]["artifact_id"])):
        current=next(t for t in rows if t["task_id"]==row["task_id"])
        assert current["latest_delivery"]=={"attempt_id":order["attempt_id"],"status":"SUBMITTED","artifact_ids":[artifact]}


def test_ordinary_revision_read_snapshot_preserves_command_lock(tmp_path,monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    db=Store(tmp_path/"snapshot.db")
    with db.transaction(read_snapshot=True):
        assert db._local.db.in_transaction
    assert db._local.db is None
    wire=Mock(in_transaction=False)
    monkeypatch.setattr(db,"backend","postgres")
    monkeypatch.setattr(db,"connect",lambda:nullcontext(wire))
    with db.transaction(read_snapshot=True):
        wire.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    assert db._local.db is None
    wire.reset_mock()
    with db.transaction():
        wire.execute.assert_called_once_with("BEGIN IMMEDIATE")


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
    tasks_url=f"/api/v1/projects/{pid}/tasks"
    assert "latest_delivery" not in client.get(tasks_url).json()[0]
    read=client.get(tasks_url+"?with_delivery=true").json()[0]
    assert read["status"]=="UNVERIFIED" and read["latest_delivery"]=={
        "attempt_id":old["attempt_id"],"status":"BLOCKED","artifact_ids":[]}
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


@pytest.mark.parametrize("case",["success","pending","broader","release-pending"])
def test_final_qa_rework_reopens_only_original_accepted_predecessor(client,tmp_path,case):
    root=declare(client,"root");declare(client,"other")
    pid,source=plan(client,tmp_path,root,qa_graph=True,extra_consumer=case=="broader")
    db=Store()
    qa=next(t for t in db.list("tasks","project_id",pid) if t["task_id"]!=source["task_id"])
    def run(key,task,retry=None):
        payload={"identity":ident("root"),"request_key":key,"native_workspace":str(tmp_path.resolve())}
        if retry:payload.update(retry_task_id=task["task_id"],retry_attempt_id=retry)
        seat=client.post(f"/api/v2/host/projects/{pid}/dispatch-next",json=payload).json()
        if task is None:task=db.get("tasks",seat["task_id"])
        assert seat["task_id"]==task["task_id"]
        cap=declare(client,seat["child_id"]);observed(client,pid,seat)
        order=claim(client,task,cap,seat["child_id"],seat["dispatch_id"]).json()
        output=client.post("/api/v2/host/results",json=result(order));assert output.status_code==201
        return order,output.json()
    def assess(key,order,output,passed=True):
        seat=dispatch(client,pid,tmp_path,key=key).json()
        declare(client,seat["child_id"],("text",));observed(client,pid,seat)
        payload={"identity":ident(seat["child_id"]),"idempotency_key":seat["dispatch_id"],"trace_id":"review",
                 "conclusion":"PASSED" if passed else "UNVERIFIED","evidence_refs":output["evidence_ids"],
                 "findings":[] if passed else [{"severity":"major","reason":"actual final QA defect"}]}
        rev=client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review",json=payload)
        assert rev.status_code==201,rev.text
        return rev.json()
    original,output=run("source",source);accepted=assess("source-review",original,output)
    qa_order,qa_output=run("qa",None if case=="broader" else qa)
    qa=db.get("tasks",qa_order["task_id"])
    url=f"/api/v2/host/projects/{pid}/dispatch-next"
    correction={"task_id":source["task_id"],"attempt_id":original["attempt_id"],"review_id":accepted["review_id"],
                "qa_attempt_id":qa_order["attempt_id"],"qa_review_id":"missing"}
    def reopen(key="correct",root_id="root",**changes):
        return client.post(url,json={"identity":ident(root_id),"request_key":key,"native_workspace":str(tmp_path.resolve()),
                                     "rework":{**correction,**changes}})
    assert reopen().status_code==409
    refused=assess("qa-review",qa_order,qa_output,False);correction["qa_review_id"]=refused["review_id"]
    assert reopen(root_id="other").status_code==403
    assert reopen(attempt_id=qa_order["attempt_id"]).status_code==409
    assert reopen(qa_review_id=accepted["review_id"]).status_code==409
    old_source=db.get("attempts",original["attempt_id"]);old_qa=db.get("attempts",qa_order["attempt_id"])
    if case=="broader":
        assert reopen().status_code==409
        return
    if case=="release-pending":
        governance.release_request(db,output["artifact_ids"][0])
        assert reopen().status_code==409
        return
    if case=="pending":
        pending=client.post(url,json={"identity":ident("root"),"request_key":"qa-retry-pending",
            "native_workspace":str(tmp_path.resolve()),"retry_task_id":qa["task_id"],"retry_attempt_id":qa_order["attempt_id"]})
        assert pending.json()["dispatch"]
        assert reopen().status_code==409
        return
    # Exact retained proof matters, not just a review row or caller narrative.
    path=Path(db.get("artifacts",qa_output["artifact_ids"][0])["storage_path"]);raw=path.read_bytes()
    try:
        path.write_bytes(raw+b"changed")
        assert reopen().status_code==409
    finally:
        path.write_bytes(raw)
    fresh=reopen().json()
    assert fresh["phase"]=="worker" and fresh["task_id"]==source["task_id"] and fresh["attempt_id"]==original["attempt_id"]
    assert fresh["rework"]["findings"]==refused["findings"]
    assert db.get("tasks",source["task_id"])["status"]=="UNVERIFIED"
    assert db.get("attempts",original["attempt_id"])==old_source and db.get("attempts",qa_order["attempt_id"])==old_qa
    assert db.get("reviews",accepted["review_id"])==accepted and db.get("reviews",refused["review_id"])==refused
    assert governance.reviewed(db,output["artifact_ids"][0])[1]["attempt_id"]==original["attempt_id"]
    with pytest.raises(HTTPException) as blocked_release:
        governance.release_request(db,output["artifact_ids"][0])
    assert blocked_release.value.status_code==409
    with pytest.raises(HTTPException) as blocked_delivery:
        governance.release(db,output["artifact_ids"][0],"old-grant")
    assert blocked_delivery.value.status_code==409
    assert not reopen().json()["dispatch"]
    assert reopen(key="new-key").status_code==409
    blocked=client.post(url,json={"identity":ident("root"),"request_key":"qa-retry-blocked",
        "native_workspace":str(tmp_path.resolve()),"retry_task_id":qa["task_id"],"retry_attempt_id":qa_order["attempt_id"]})
    assert not blocked.json()["dispatch"]
    cap=declare(client,fresh["child_id"]);observed(client,pid,fresh)
    new=claim(client,source,cap,fresh["child_id"],fresh["dispatch_id"]).json()
    assert new["attempt_id"]!=original["attempt_id"]
    assert {k:v for k,v in new["charter"]["rules"].items() if k!="writer"}=={k:v for k,v in original["charter"]["rules"].items() if k!="writer"}
    out=client.post("/api/v2/host/results",json=result(new));assert out.status_code==201,out.text
    new_review=assess("new-source-review",new,out.json())
    assert reopen(key="stale-qa",attempt_id=new["attempt_id"],review_id=new_review["review_id"]).status_code==409
    latest,final=run("qa-retry",qa,qa_order["attempt_id"])
    assert latest["upstream_artifacts"][0]["artifact_id"]==out.json()["artifact_ids"][0]
    assert assess("qa-retest",latest,final)["conclusion"]=="PASSED"
    assert db.get("projects",pid)["status"]=="COMPLETED"
    assert governance.release_request(db,out.json()["artifact_ids"][0])["status"]=="PENDING"
    with pytest.raises(HTTPException) as still_stale:
        governance.release_request(db,output["artifact_ids"][0])
    assert still_stale.value.status_code==409
