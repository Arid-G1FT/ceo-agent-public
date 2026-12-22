from hashlib import sha256
from pathlib import Path

import pytest
from fastapi import HTTPException


def test_peers_discover_and_resolve_directly_with_read_receipts(lab):
    p = lab.project({"key": "spec"}, {"key": "ui"})
    a = lab.claim(p.tasks["spec"], lab.cap("designer", "antigravity"))
    b = lab.claim(p.tasks["ui"], lab.cap("builder", "claude-code"))
    peers = lab.command(a, "peers", responsibility="ui")["items"]
    assert len(peers) == 1 and peers[0]["task_id"] == p.tasks["ui"]
    assert "lease_id" not in peers[0] and "fencing_token" not in peers[0]
    request = dict(recipient_task_id=peers[0]["task_id"], content="Which input bytes?",
                   topic="record encoding", client_message_id="ask")
    receipt = lab.command(a, "send", **request)
    assert lab.command(a, "send", **request) == receipt
    lab.command(a, "send", 409, **{**request, "content": "different"})
    cid = receipt["collaboration_id"]
    lab.post(f"/api/v1/collaborations/{cid}/resolve", {}, 403)
    lab.post(f"/api/v1/collaborations/{cid}/messages", {"sender_node_id": a["node_id"],
             "client_message_id": "bypass", "content": "injected"}, 403)
    assert lab.command(a, "inbox")["sent"][0]["read_at"] is None
    mail = lab.command(b, "inbox")["received"][0]
    assert mail["content"] == request["content"]
    lab.command(a, "ack", 403, message_id=mail["message_id"])
    lab.command(b, "ack", message_id=mail["message_id"])
    assert lab.command(a, "inbox")["sent"][0]["read_at"]
    lab.command(b, "send", recipient_task_id=p.tasks["spec"], collaboration_id=cid,
                content="Hash the original bytes.", client_message_id="answer")
    lab.command(b, "resolve", 403, collaboration_id=cid, adoption="hash input")
    result = lab.command(a, "resolve", collaboration_id=cid, adoption="hash input")
    assert result["status"] == "RESOLVED" and result["closed_by"] == a["attempt_id"]
    assert lab.command(a, "inbox")["received"][0]["content"] == "Hash the original bytes."
    assert len(lab.db.list("collaboration_messages")) == 2


def test_direct_question_cannot_be_abandoned_on_submission(lab):
    p = lab.project({"key": "a"}, {"key": "b"}, {"key": "other"})
    a = lab.claim(p.tasks["a"], lab.cap("a"))
    b = lab.claim(p.tasks["b"], lab.cap("b"))
    request = lab.command(a, "send", topic="window", content="Which minutes?", client_message_id="ask",
                          recipient_task_id=b["task_id"])
    cid = request["collaboration_id"]
    for order in (a, b):
        lab.submit(order, status=409)
    assert not lab.db.list("artifacts")
    lab.command(b, "ack", message_id=request["message_id"])
    lab.submit(b, status=409)
    lab.submit(lab.claim(p.tasks["other"], lab.cap("other")))
    lab.command(b, "send", collaboration_id=cid, content="[0,1440)", client_message_id="reply",
                recipient_task_id=a["task_id"])
    lab.submit(a, status=409)
    lab.command(a, "resolve", collaboration_id=cid, adoption="apply day boundary")
    lab.submit(b)
    lab.submit(a)


@pytest.mark.parametrize("lost", [0, 1])
@pytest.mark.parametrize("stop", ["cancel", "revoke"])
def test_peer_loss_escalates_without_fabricating_adoption(lab, lost, stop):
    p = lab.project({"key": "a"}, {"key": "b"})
    pair = [lab.claim(p.tasks[k], lab.cap(k)) for k in ("a", "b")]
    msg = lab.command(pair[0], "send", topic="window", content="Which day?", client_message_id="ask",
                      recipient_task_id=pair[1]["task_id"])
    if stop == "cancel":
        lab.post(f"/attempts/{pair[lost]['attempt_id']}/cancel", {})
    else:
        lab.post(f"/api/v1/responsibilities/{pair[lost]['node_id']}/revoke", {})
    result = lab.submit(pair[1-lost])
    assert result == lab.submit(pair[1-lost])
    lab.review(result)
    thread = lab.db.get("collaborations", msg["collaboration_id"])
    assert thread["status"] == "ESCALATED" and not thread.get("closed_by") and not thread.get("adoption")
    decision, = lab.db.list("decisions")
    assert decision["decision_id"] == thread["decision_id"] and decision["status"] == "PENDING"
    assert decision["requested_action"]["type"] == "COLLABORATION_PEER_UNAVAILABLE"
    assert lab.db.get("projects", p.id)["status"] == "ACTIVE"


@pytest.mark.parametrize("accepted", [False, True])
def test_historical_open_thread_with_submitted_peer_can_escalate(lab, accepted):
    p = lab.project({"key": "a"}, {"key": "b"})
    a, b = [lab.claim(p.tasks[k], lab.cap(k)) for k in ("a", "b")]
    result = lab.submit(b)
    if accepted:
        lab.review(result)
    # Prior releases allowed a participant to submit before closure.
    thread = lab.db.insert("collaborations", {"project_id": p.id, "topic": "old", "status": "OPEN",
        "initiator_task_id": b["task_id"], "participant_task_ids": [a["task_id"], b["task_id"]]})
    lab.submit(a)
    assert lab.db.get("collaborations", thread["collaboration_id"])["status"] == "ESCALATED"
    assert len(lab.db.list("decisions")) == 1


def test_direct_questions_need_an_available_peer(lab):
    p = lab.project({"key": "a"}, {"key": "b"}, {"key": "later", "dependencies": ["a"]},
                    {"key": "l2", "deerflow_context": "work-order/v1"},
                    {"key": "file", "charter": {"network": "host_policy", "require_native_receipt": True,
                                                "native_json_file": "fixed.json"}})
    a = lab.claim(p.tasks["a"], lab.cap("a"))
    b = lab.claim(p.tasks["b"], lab.cap("b"))
    lab.submit(b)
    for key in ("later", "file", "b", "l2"):
        lab.command(a, "send", 403, topic="clarify", content="Which rule?", client_message_id="ask-" + key,
                    recipient_task_id=p.tasks[key])
    assert not lab.db.list("collaborations")
    lab.submit(a)


def test_deerflow_only_charter_is_not_an_interactive_peer(lab):
    pid = lab.post("/api/v1/projects", {"title": "Graph", "goal": "graph"})["project_id"]
    node = dict(profile="workflow_worker", mission="check", reason="work", budget={"requests": 2, "tokens": 2000})
    plan = lab.post(f"/projects/{pid}/plan", {
        "nodes": [dict(node, key=k, title=k, permissions=[k]) for k in ("text", "deerflow")],
        "tasks": [dict(key=k, node=k, title=k, description="work", charter={"tools": [k]})
                  for k in ("text", "deerflow")]})
    a = lab.claim(plan["tasks"][0]["task_id"], lab.cap("a"))
    assert not lab.command(a, "peers")["items"]


def test_cross_project_and_stale_leases_cannot_teach_or_read(lab):
    p = lab.project({"key": "first"})
    q = lab.project({"key": "other"})
    a = lab.claim(p.tasks["first"], lab.cap("a"))
    b = lab.claim(q.tasks["other"], lab.cap("b"))
    assert lab.command(a, "peers")["items"] == []
    lab.command(a, "send", 403, recipient_task_id=b["task_id"], content="info", topic="t", client_message_id="m")
    lab.command(a, "inbox", 403, identity=b["identity"])
    lab.post(f"/attempts/{a['attempt_id']}/cancel", {})
    lab.command(a, "inbox", 409)


def test_reviewed_versions_are_pinned_to_the_consuming_order(lab):
    p = lab.project({"key": "spec"}, {"key": "consume", "dependencies": ["spec"]},
                    {"key": "revision", "dependencies": ["spec"]},
                    {"key": "next", "dependencies": ["revision"]})
    spec = lab.claim(p.tasks["spec"], lab.cap("spec"))
    one = lab.submit(spec, "first")
    lab.review(one)
    v1 = one["artifact_ids"][0]
    consumer = lab.claim(p.tasks["consume"], lab.cap("old"))
    first = lab.command(consumer, "consume", artifact_id=v1)
    assert first["content"] == "first" and first["version"] == "1"
    revision = lab.claim(p.tasks["revision"], lab.cap("revision"))
    lab.post("/results", {**lab.lease(revision), "attempt_id": revision["attempt_id"],
             "idempotency_key": "invalid", "trace_id": "x", "status": "FAILED", "summary": "failed",
             "artifacts": [{"name": "proof.txt", "content": "draft", "supersedes": v1}]}, 422)
    lab.submit(revision, "other", status=422, artifacts=[{"name": "other", "content": "other"},
               {"name": "proof.txt", "content": "draft", "supersedes": v1}])
    lab.submit(revision, "first", status=409, artifact={"supersedes": v1})
    two = lab.submit(revision, "second", artifact={"supersedes": v1})
    v2 = two["artifact_ids"][0]
    lab.command(consumer, "consume", 403, artifact_id=v2)
    lab.claim(p.tasks["next"], lab.cap("next"), status=409)
    lab.review(two)
    newer = lab.claim(p.tasks["next"], lab.cap("next"))
    second = lab.command(newer, "consume", artifact_id=v2)
    assert second["version"] == "2" and second["sha256"] != first["sha256"]
    assert second["supersedes"] == v1 and second["content"] == "second"
    assert lab.command(consumer, "consume", artifact_id=v1)["content"] == "first"
    lab.command(consumer, "consume", 403, artifact_id=v2)
    late = lab.submit(consumer, "consumed v1")
    assert late["inputs"][0]["sha256"] == first["sha256"]
    assert late["inputs"][0]["artifact_id"] == v1
    Path(lab.db.get("artifacts", v2)["storage_path"]).write_bytes(b"corrupt")
    lab.command(newer, "consume", 409, artifact_id=v2)
    assert lab.db.get("artifacts", v1)["sha256"] == first["sha256"]


def simulate_restore_error(monkeypatch, aid, **changes):
    """Inject inconsistent reads without changing immutable artifact records."""
    from services.control_plane.store import Store
    get = Store.get

    def read(db, table, key):
        record = get(db, table, key)
        return {**record, **changes} if table == "artifacts" and key == aid else record

    monkeypatch.setattr(Store, "get", read)


@pytest.mark.parametrize("fault", ["evidence", "statement", "owner", "review", "path", "bytes", "rehashed", "version"])
def test_host_handoff_rechecks_accepted_source_before_claim_and_reuse(lab, monkeypatch, fault):
    from services.control_plane.governance import release_request
    p = lab.project({"key": "src"}, {"key": "old", "dependencies": ["src"]},
                    {"key": "new", "dependencies": ["src"]},
                    {"key": "mixed", "dependencies": ["src"], "deerflow_context": "work-order/v1"})
    source = lab.claim(p.tasks["src"], lab.cap("writer"))
    submitted = lab.submit(source, "abc")
    review = lab.review(submitted)
    old = lab.claim(p.tasks["old"], lab.cap("reader"))
    aid = submitted["artifact_ids"][0]
    path = Path(lab.db.get("artifacts", aid)["storage_path"])
    if fault == "evidence":
        lab.db.update("evidence", submitted["evidence_ids"][0], {"task_id": old["task_id"]})
    elif fault == "statement":
        lab.db.update("evidence", submitted["evidence_ids"][0], {"statement": "rewritten after acceptance"})
    elif fault == "owner":
        simulate_restore_error(monkeypatch, aid, host_identity=old["identity"])
    elif fault == "review":
        lab.db.update("reviews", review["review_id"], {"host_identity": source["identity"]})
    elif fault == "path":
        other = lab.tmp / "other.txt"
        other.write_bytes(path.read_bytes())
        simulate_restore_error(monkeypatch, aid, storage_path=str(other))
    elif fault == "version":
        simulate_restore_error(monkeypatch, aid, version="7")
    else:
        path.write_bytes(b"abd")
        if fault == "rehashed":
            simulate_restore_error(monkeypatch, aid, sha256=sha256(b"abd").hexdigest())
    lab.command(old, "consume", 409, artifact_id=aid)
    with pytest.raises(HTTPException) as refused:
        release_request(lab.db, aid)
    assert refused.value.status_code == 409
    for name in ("new", "mixed"):
        lab.claim(p.tasks[name], lab.cap(name, tools=["text", "deerflow"]), status=409)
        assert not lab.db.get("tasks", p.tasks[name])["attempt_ids"]


def test_review_cannot_accept_a_file_outside_the_artifact_store(lab, monkeypatch):
    p = lab.project({"key": "src"})
    sent = lab.submit(lab.claim(p.tasks["src"], lab.cap("writer")))
    aid = sent["artifact_ids"][0]
    other = lab.tmp / "outside"
    other.write_bytes(Path(lab.db.get("artifacts", aid)["storage_path"]).read_bytes())
    simulate_restore_error(monkeypatch, aid, storage_path=str(other))
    lab.post(f"/attempts/{sent['attempt_id']}/review", {
        "identity": lab.cap("reviewer")["declaration"]["identity"], "idempotency_key": "reviewer",
        "conclusion": "PASSED", "trace_id": "review", "evidence_refs": sent["evidence_ids"]}, 409)
    assert not lab.db.get("attempts", sent["attempt_id"])["review_id"]


def test_attachment_requires_an_accepted_authorized_source(lab):
    p = lab.project({"key": "spec"}, {"key": "a", "dependencies": ["spec"]}, {"key": "b"})
    one = lab.submit(lab.claim(p.tasks["spec"], lab.cap("spec")), "shared")
    lab.review(one)
    aid = one["artifact_ids"][0]
    a = lab.claim(p.tasks["a"], lab.cap("a"))
    b = lab.claim(p.tasks["b"], lab.cap("b"))
    lab.command(b, "consume", 403, artifact_id=aid)
    lab.command(a, "send", topic="handoff", content="check shared", client_message_id="share",
                recipient_task_id=b["task_id"], artifact_id=aid)
    assert lab.command(b, "consume", artifact_id=aid)["content"] == "shared"
    other = lab.project({"key": "other"})
    c = lab.claim(other.tasks["other"], lab.cap("c"))
    lab.submit(c, "wrong", status=403, artifact={"supersedes": aid})
