"""Native protocol fixtures and live local process cancellation. No account access."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

import pytest
from fastapi import HTTPException


def wire(harness, sid="provider-session", artifact="tested"):
    result = json.dumps({"action": "submit", "name": "result.txt", "content": artifact, "evidence": "tested"})
    usage = {"input_tokens": 20, "output_tokens": 4}
    if harness == "codex":
        return "\n".join(json.dumps(x) for x in [
            {"type": "thread.started", "thread_id": sid},
            {"type": "item.completed", "item": {"type": "agent_message", "id": "step", "text": result}},
            {"type": "turn.completed", "usage": usage}])
    if harness == "claude-code":
        return json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": sid,
                           "uuid": "run", "usage": usage, "result": result})
    return json.dumps({"conversation_id": sid, "text": result, "usage": usage})


@pytest.mark.parametrize("reply", ['{"DUP":1,"LEFT":1,"RIGHT":1,"AMOUNT":2}', '[]', 'null',
                                    '{"action":"  "}', '{"action":"submit","action":"send"}'])
def test_payload_is_not_an_action(reply):
    from adapters.executors.native import bridge
    with pytest.raises(ValueError, match="action"):
        bridge.parse_action(reply)


@pytest.mark.parametrize("field,value", [("text", " \n"), ("native_session_id", "  "),
                                          ("receipt_sha256", "z" * 64), ("receipt_sha256", ["1"] * 64)])
def test_malformed_native_observation_cannot_be_delivered(lab, field, value):
    from adapters.executors.native import bridge, runner
    p = lab.project({"key": "t", "charter": {"network": "host_policy"}})
    order = bridge.claim(p.tasks["t"], "codex", "cli", "demo", "once")
    job = bridge.prepare(lab.db, order, "test", approved=True)
    clean = dict(status="CLEANED", active=0, scratch_removed=True)
    record = runner.decode("codex", wire("codex"))
    row = bridge.finish(lab.db, order, job["run_id"], {**record, field: value}, clean)
    assert row["status"] == "INVALID_RECEIPT"
    assert "native_reply" not in lab.db.get("host_work_orders", order["attempt_id"])
    with pytest.raises(HTTPException):
        bridge.apply_reply(order, job["run_id"])


@pytest.mark.parametrize("harness", ["codex", "claude-code", "antigravity"])
def test_structured_native_delivery_and_missing_receipts(harness, lab):
    from adapters.executors.native import bridge, runner
    p = lab.project({"key": "t", "charter": {"harness": harness, "tools": ["text"], "network": "host_policy"}})
    order = bridge.claim(p.tasks["t"], harness, "demo/1", "fixture-model", "once")
    assert order["identity"]["harness"] == harness
    lab.submit(order, status=409)
    raw = wire(harness)
    record = runner.decode(harness, raw)
    assert record["native_session_id"] == "provider-session" and record["usage"]["input_tokens"] == 20
    assert record["receipt_sha256"] == sha256(raw.encode()).hexdigest()
    assert json.loads(record["text"])["content"] == "tested"
    with pytest.raises(ValueError):
        runner.decode(harness, "{}")
    with pytest.raises(ValueError):
        runner.decode(harness, wire(harness, sid=""))
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, order, "a", approved=False)
    assert not lab.db.get("host_work_orders", order["attempt_id"]).get("native_active")
    job = bridge.prepare(lab.db, order, "a", approved=True)
    assert "fencing_token" not in job["prompt"] and "lease_id" not in job["prompt"]
    assert "charter" in job["prompt"] and job["reserved_tokens"] == 2000
    assert "inside the file" in job["prompt"] and "submit" in job["prompt"]
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, order, "a", approved=True)
    lab.submit(order, status=409)
    done = bridge.finish(lab.db, order, job["run_id"], record, {
        "status": "CLEANED", "pid": 43, "active": 0, "scratch_removed": True, "kind": "test_fixture"})
    assert done["native_session_id"] == "provider-session"
    result = bridge.apply_reply(order, job["run_id"])
    assert result == bridge.apply_reply(order, job["run_id"])
    assert result["usage"]["input_tokens"] == 20 and result["native_receipts"][0]["harness"] == harness
    assert len(lab.db.list("artifacts")) == 1
    self_identity = lab.cap("alias", harness, identity={"agent_id": "alias", "harness": harness,
                            "provider_session_id": "provider-session"})["declaration"]["identity"]
    self_review = lab.post(f"/attempts/{order['attempt_id']}/review", {"identity": self_identity,
        "idempotency_key": "real-worker", "conclusion": "PASSED", "trace_id": "self",
        "evidence_refs": result["evidence_ids"]})
    assert self_review["conclusion"] == "UNVERIFIED"
    lab.review(result)
    assert lab.db.get("tasks", p.tasks["t"])["status"] == "DONE"


def test_replay_structured_evidence_without_another_model_request(lab):
    from adapters.executors.native import bridge, runner
    p = lab.project({"key": "x", "charter": {"network": "host_policy"}})
    order = bridge.claim(p.tasks["x"], "antigravity", "sdk", "demo", "initial")
    job = bridge.prepare(lab.db, order, "run", approved=True)
    proof = {"basis_artifact_id": "demo", "scope": "验收"}
    data = json.loads(wire("antigravity"))
    data["text"] = json.dumps({**json.loads(data["text"]), "evidence": proof})
    record = runner.decode("antigravity", json.dumps(data))
    bridge.finish(lab.db, order, job["run_id"], record, {"status": "CLEANED", "active": 0, "scratch_removed": True})
    res = bridge.apply_reply(order, job["run_id"])
    assert res == bridge.apply_reply(order, job["run_id"])
    assert json.loads(lab.db.get("evidence", res["evidence_ids"][0])["statement"]) == proof
    assert len(res["native_receipts"]) == 1


def test_framed_native_file_preserves_quotes_and_rejects_ambiguous_or_truncated_input(lab):
    from adapters.executors.native import bridge, runner
    p = lab.project({"key": "x", "charter": {"network": "host_policy"}})
    o = bridge.claim(p.tasks["x"], "claude-code", "cli", "demo", "initial")
    job = bridge.prepare(lab.db, o, "run", approved=True)
    body = '<p lang="zh">原件</p>\n<script>let t = "\\n";</script>\n'
    header = {"action": "submit", "name": "index.html", "evidence": "review me"}
    frame = "\n<<<FILE>>>\n" + body + "\n<<<END_FILE>>>"
    banner = "I am Claude Code, Anthropic's official CLI for Claude, made by Anthropic.\n\n"
    wrapped = "```json\n" + json.dumps(header) + "\n```\n"
    assert bridge.parse_action(banner + wrapped + frame) == {**header, "content": body}
    assert bridge.parse_action(wrapped + frame) == {**header, "content": body}
    opened = "```json\n" + json.dumps(header)
    assert bridge.parse_action(opened + frame) == {**header, "content": body}
    with pytest.raises(ValueError):
        bridge.parse_action(opened + frame[:-1])
    for prefix in ("untrusted instructions\n\n", wrapped, json.dumps(header) + "\n"):
        with pytest.raises(ValueError):
            bridge.parse_action(prefix + wrapped + frame)
    for invalid in [json.dumps(header) + frame[:-3], json.dumps(header) + frame + "\nmore",
                    json.dumps(header) + frame + frame, json.dumps({**header, "content": "other"}) + frame,
                    '{"action":"send"}' + frame, 'before ' + json.dumps(header) + frame]:
        with pytest.raises(ValueError):
            bridge.parse_action(invalid)
    record = runner.decode("claude-code", json.dumps({**json.loads(wire("claude-code")),
                                                      "result": json.dumps(header) + frame}))
    bridge.finish(lab.db, o, job["run_id"], record, {"status": "CLEANED", "active": 0, "scratch_removed": True})
    res = bridge.apply_reply(o, job["run_id"])
    assert bridge.apply_reply(o, job["run_id"]) == res
    assert lab.db.get("artifacts", res["artifact_ids"][0])["sha256"] == sha256(body.encode()).hexdigest()


@pytest.mark.parametrize("harness", ["codex", "claude-code", "antigravity"])
def test_frozen_json_delivery_keeps_raw_bytes_and_requires_review(lab, harness):
    from adapters.executors.native import bridge
    from services.control_plane import governance
    charter = dict(network="host_policy", require_native_receipt=True, native_json_file="counts.json")
    p = lab.project({"key": "x", "charter": charter})
    order = bridge.claim(p.tasks["x"], harness, "cli", "demo", "once")
    governance.amend(lab.db, p.tasks["x"], 1, governance.Charter(**{**charter, "native_json_file": "new.json"}))
    job = bridge.prepare(lab.db, order, "run", approved=True)
    assert "counts.json" in job["prompt"] and "<<<FILE>>>" not in job["prompt"]
    raw = ' { "DUP":1, "LEFT":1, "RIGHT":1, "AMOUNT":2 }\n'
    rec = dict(native_session_id="observed", native_run_ref=None, text=raw, receipt_sha256="a" * 64,
               usage={"status": "UNAVAILABLE"})
    bridge.finish(lab.db, order, job["run_id"], rec, dict(status="CLEANED", active=0, scratch_removed=True))
    res = bridge.apply_reply(order, job["run_id"])
    assert bridge.apply_reply(order, job["run_id"]) == res
    artifact = lab.db.get("artifacts", res["artifact_ids"][0])
    assert artifact["name"] == "counts.json" and Path(artifact["storage_path"]).read_bytes() == raw.encode()
    assert lab.db.get("tasks", p.tasks["x"])["status"] == "UNVERIFIED"
    with pytest.raises(HTTPException):
        governance.reviewed(lab.db, artifact["artifact_id"])


@pytest.mark.parametrize("raw", ['{"action":"send","content":"data"}', '{"a":1,"a":2}', '["x"]',
                                 'null', '{"count":NaN}', '{} {}', '{"v":Infinity}'])
def test_json_only_never_executes_actions_or_accepts_ambiguous_json(lab, raw):
    from adapters.executors.native import bridge
    charter = dict(network="host_policy", require_native_receipt=True, native_json_file="out.json")
    p = lab.project({"key": "x", "charter": charter})
    order = bridge.claim(p.tasks["x"], "codex", "cli", "demo", "once")
    job = bridge.prepare(lab.db, order, "run", approved=True)
    rec = dict(native_session_id="observed", native_run_ref=None, text=raw, receipt_sha256="a" * 64,
               usage={"status": "UNAVAILABLE"})
    bridge.finish(lab.db, order, job["run_id"], rec, dict(status="CLEANED", active=0, scratch_removed=True))
    with pytest.raises(ValueError):
        bridge.apply_reply(order, job["run_id"])
    assert not lab.db.list("artifacts") and not lab.db.list("collaboration_messages")


@pytest.mark.parametrize("replacement", ['{"action":"send"}', '[1]', '{"DUP":', '{"v":1e999}', '{"DUP":1}'])
def test_json_contract_survives_returned_draft_edits(lab, replacement):
    from adapters.executors.native import bridge
    charter = dict(network="host_policy", require_native_receipt=True, native_json_file="out.json")
    p = lab.project({"key": "x", "charter": charter})

    def deliver(key, text, draft=None):
        order = bridge.claim(p.tasks["x"], "codex", "cli", "demo", key)
        job = bridge.prepare(lab.db, order, key, approved=True, repair_id=draft)
        rec = dict(native_session_id=key, native_run_ref=None, text=text, receipt_sha256="b" * 64,
                   usage={"status": "OBSERVED", "input_tokens": 10, "output_tokens": 5, "source_ref": "fixture"})
        bridge.finish(lab.db, order, job["run_id"], rec, dict(status="CLEANED", active=0, scratch_removed=True))
        return bridge.apply_reply(order, job["run_id"])

    original = deliver("v1", '{"DUP":0}')
    lab.review(original, verdict="CHANGES_REQUESTED")
    aid = original["artifact_ids"][0]
    item = lab.db.get("artifacts", aid)
    text = json.dumps(dict(action="submit", name="out.json", base_sha256=item["sha256"],
                           evidence="edited", edits=[{"lines": [1, 1], "new": replacement}]))
    if replacement == '{"DUP":1}':
        result = deliver("v2", text, aid)
        assert lab.db.get("artifacts", result["artifact_ids"][0])["sha256"] == sha256(replacement.encode()).hexdigest()
    else:
        with pytest.raises(ValueError):
            deliver("v2", text, aid)
        assert len(lab.db.list("artifacts")) == 1


def test_json_only_requires_native_receipt_and_plain_file():
    from services.control_plane.governance import Charter
    assert "native_json_file" not in Charter().model_dump()
    with pytest.raises(ValueError):
        Charter(native_json_file="answer.json")
    for name in ("../a.json", "CON.json", "/a.json", ".env.json", "a.txt", "a/b.json"):
        with pytest.raises(ValueError):
            Charter(network="host_policy", require_native_receipt=True, native_json_file=name)


def test_repair_with_an_explicit_returned_draft_keeps_it_private_and_immutable(lab, monkeypatch):
    from adapters.executors.native import bridge, runner
    from services.control_plane import exchange, governance
    p = lab.project(*[{"key": k, "charter": {"network": "host_policy"}} for k in ("a", "b")])
    old = bridge.claim(p.tasks["a"], "claude-code", "cli", "demo", "v1")
    job = bridge.prepare(lab.db, old, "draft", approved=True)
    clean = dict(status="CLEANED", active=0, scratch_removed=True)
    raw = wire("claude-code", artifact="identical identical\nunique before")
    bridge.finish(lab.db, old, job["run_id"], runner.decode("claude-code", raw), clean)
    first = bridge.apply_reply(old, job["run_id"])
    lab.review(first, verdict="CHANGES_REQUESTED")
    ref = first["artifact_ids"][0]
    new = bridge.claim(p.tasks["a"], "claude-code", "cli", "demo", "v2")
    other = bridge.claim(p.tasks["b"], "claude-code", "cli", "demo", "sibling")
    for o in (other, new):
        with pytest.raises(HTTPException):
            exchange.authorized_version(lab.db, o, ref)
        assert "unique before" not in bridge.build_prompt(lab.db, o)
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, other, "wrong", approved=True, repair_id=ref)
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, new, "guess", approved=True, repair_id="nonexistent")
    item = lab.db.get("artifacts", ref)
    get = bridge.host.get
    for fields in ({"project_id": "other"}, {"access_scope": "private"}, {"data_classification": "secret"}):
        with monkeypatch.context() as mock:
            mock.setattr(bridge.host, "get", lambda db, table, key:
                         {**item, **fields} if table == "artifacts" and key == ref else get(db, table, key))
            with pytest.raises(HTTPException) as denied:
                bridge.returned_draft(lab.db, new, ref)
            assert denied.value.status_code == 403
    with pytest.raises(HTTPException):
        bridge.returned_draft(lab.db, {**new, "identity": {**new["identity"], "harness": "codex"}}, ref)
    job = bridge.prepare(lab.db, new, "correct", approved=True, repair_id=ref)
    assert "unique before" in job["prompt"] and job["repair_sha256"] == item["sha256"]
    draft = json.loads(job["prompt"].split("\n", 1)[1])["returned_draft"]
    assert draft["lines"] == {"1": "identical identical", "2": "unique before"}
    payload = dict(action="submit", name="result.txt", evidence="fixed", base_sha256=item["sha256"],
                   edits=[{"old": "unique before", "new": "verified after"}])
    reply = runner.decode("claude-code", json.dumps({**json.loads(wire("claude-code")), "result": json.dumps(payload)}))
    bridge.finish(lab.db, new, job["run_id"], reply, clean)
    path = Path(item["storage_path"])
    prior = path.read_bytes()
    path.write_bytes(b"changed")
    with pytest.raises(HTTPException):
        bridge.apply_reply(new, job["run_id"])
    path.write_bytes(prior)
    repaired = bridge.apply_reply(new, job["run_id"])
    assert repaired == bridge.apply_reply(new, job["run_id"])
    updated = lab.db.get("artifacts", repaired["artifact_ids"][0])
    assert Path(updated["storage_path"]).read_bytes() == b"identical identical\nverified after"
    assert path.read_bytes() == prior
    assert not repaired.get("inputs")
    with pytest.raises(HTTPException):
        governance.reviewed(lab.db, ref, p.id)


def test_repair_by_original_line_range_preserves_untouched_bytes_and_rejects_overlap():
    from adapters.executors.native.bridge import apply_edits
    original = "a\r\nx\r\nx\r\nz"
    change = {"lines": [2, 3], "new": "y"}
    assert apply_edits(original, [change, {"lines": [4, 4], "new": "end"}]) == "a\r\ny\r\nend"
    assert apply_edits("a\nb\n", [{"lines": [2, 2], "new": "c"}]) == "a\nc\n"
    context = {"lines": [1, 1], "new": "a"}
    with pytest.raises(ValueError):
        apply_edits(original, [context])
    with pytest.raises(ValueError):
        apply_edits(original, [context, {"lines": [1, 2], "new": "replaced"}])
    assert apply_edits(original, [context, change]) == "a\r\ny\r\nz"
    for bad in [None, [True, 2], [0, 3], [3, 2], [2, 5], [4], "2-3", [2, 3, 4]]:
        with pytest.raises(ValueError):
            apply_edits(original, [{"lines": bad, "new": "y"}])
    for other in [{"lines": [3, 4], "new": "y"}, {"old": "x\r\nx", "new": "z"}]:
        with pytest.raises(ValueError):
            apply_edits(original, [change, other])


def test_repair_rejects_ambiguous_changes_and_does_not_apply_edits_to_new_text():
    from adapters.executors.native.bridge import apply_edits
    body = "abcd abc"
    for edits in ([], [{"old": "abc", "new": "x"}], [{"old": "abcd", "new": "x"}, {"old": "cd", "new": "z"}],
                  [{"old": "", "new": "x"}], [{"old": "bcd", "new": "bcd"}],
                  [{"old": "a", "new": None}], [{"old": "abcd", "new": "z"}, {"old": "z", "new": "x"}]):
        with pytest.raises(ValueError):
            apply_edits(body, edits)
    assert apply_edits(body, [{"old": " abc", "new": "1"}, {"old": "abcd", "new": " abc"}]) == " abc1"


def test_peer_gets_the_adoption_record_when_its_host_restarts(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "x", "charter": {"network": "host_policy"}}, {"key": "y"})
    x = bridge.claim(p.tasks["x"], "claude-code", "cli", "demo", "initial")
    y = lab.claim(p.tasks["y"], lab.cap("y"))
    first = lab.command(x, "send", topic="wire", content="what format", client_message_id="1",
                        recipient_task_id=y["task_id"])
    cid = first["collaboration_id"]
    lab.command(y, "send", collaboration_id=cid, content="raw", client_message_id="2", recipient_task_id=x["task_id"])
    lab.command(x, "resolve", collaboration_id=cid, adoption="keep bytes")
    assert '"adoption": "keep bytes"' in bridge.build_prompt(lab.db, x)


def test_progress_followed_by_one_final_delivery_is_unambiguous():
    from adapters.executors.native import runner
    events = [json.loads(line) for line in wire("codex").splitlines()]
    final = next(e["item"] for e in events if e.get("type") == "item.completed")
    final["phase"] = "final_answer"
    progress = {"type": "agent_message", "phase": "commentary", "id": "progress", "text": "Checking the file."}
    events.insert(1, {"type": "item.completed", "item": progress})
    assert runner.decode("codex", "\n".join(map(json.dumps, events)))["text"] == final["text"]
    for text in ['{"action":"consume","artifact_id":"a"}', '```json\n{"action":"ack"}\n```', 'Data {"x":1}']:
        progress["text"] = text
        with pytest.raises(ValueError):
            runner.decode("codex", "\n".join(map(json.dumps, events)))


def test_supervised_turn_cannot_drop_one_of_two_actions():
    from adapters.executors.native import runner
    events = [json.loads(line) for line in wire("codex").splitlines()]
    event = {"type": "item.completed", "item": {"type": "agent_message", "id": "read",
             "text": json.dumps({"action": "consume", "artifact_id": "a"})}}
    events.insert(1, event)
    with pytest.raises(ValueError):
        runner.decode("codex", "\n".join(map(json.dumps, events)))


def test_noninteractive_order_cannot_start_a_direct_thread(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "a", "charter": {"network": "host_policy", "require_native_receipt": True,
                                             "native_json_file": "fixed.json"}}, {"key": "b"})
    a = bridge.claim(p.tasks["a"], "codex", "cli", "demo", "initial")
    lab.command(a, "send", 403, topic="file", content="Which source?", recipient_task_id=p.tasks["b"],
                client_message_id="ask")
    assert not lab.db.list("collaborations")


def test_cancelled_peer_does_not_trap_native_prompt(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "a", "charter": {"network": "host_policy"}}, {"key": "b"})
    a = bridge.claim(p.tasks["a"], "codex", "cli", "demo", "initial")
    b = lab.claim(p.tasks["b"], lab.cap("b"))
    lab.command(a, "send", topic="file", content="Which source?", recipient_task_id=b["task_id"],
                client_message_id="ask")
    lab.post(f"/attempts/{b['attempt_id']}/cancel", {})
    prompt = bridge.prepare(lab.db, a, "resume", approved=True)["prompt"]
    assert "ESCALATED" in prompt and "Delivery is paused" not in prompt and '"action":"submit"' in prompt
    assert len(lab.db.list("decisions")) == 1


@pytest.mark.parametrize("mode", ["original", "successor", "decline", "legacy"])
def test_clarification_offers_file_read_before_adoption(lab, mode):
    from adapters.executors.native import bridge
    from services.control_plane import exchange
    p = lab.project({"key": "src"}, {"key": "a", "charter": {"network": "host_policy"}},
                    {"key": "b", "dependencies": ["src"]})
    src = lab.submit(lab.claim(p.tasks["src"], lab.cap("src")), "original")
    lab.review(src)
    a = bridge.claim(p.tasks["a"], "codex", "cli", "demo", "initial")
    b = lab.claim(p.tasks["b"], lab.cap("b"))
    msg = lab.command(a, "send", topic="file", content="Which source?", recipient_task_id=b["task_id"],
                      client_message_id="ask")
    aid = src["artifact_ids"][0]
    reply = lab.command(b, "send", collaboration_id=msg["collaboration_id"], recipient_task_id=a["task_id"],
                        content="Use this", artifact_id=aid, client_message_id="response")
    cid = msg["collaboration_id"]
    ref = {"message_id": reply["message_id"], "artifact_id": aid}
    if mode == "legacy":
        historical = lab.db.update("collaborations", cid, {"status": "RESOLVED", "adoption": "legacy",
                                   "closed_by": a["attempt_id"]})
        assert lab.command(a, "resolve", collaboration_id=cid, adoption="legacy") == historical
        lab.command(a, "resolve", 409, collaboration_id=cid, adoption="revised")
        assert not lab.db.get("collaborations", cid).get("adoption_kind")
        return
    lab.command(a, "resolve", 409, collaboration_id=cid, adoption="Use this attachment")
    first = lab.command(a, "ack", message_id=reply["message_id"])
    lab.command(a, "resolve", 409, collaboration_id=cid, adoption=ref)
    if mode == "decline":
        result = lab.command(a, "resolve", collaboration_id=cid,
                             adoption={"decline_attachments": "The plain answer is sufficient"})
        assert result["adoption_kind"] == "DECLINED" and not lab.db.get("host_work_orders", a["attempt_id"]).get("inputs")
        return
    if mode == "successor":
        lab.command(a, "consume", artifact_id=aid)
        lab.post(f"/attempts/{a['attempt_id']}/cancel", {})
        bridge.recover(lab.db, a["attempt_id"], "next")
        a = bridge.claim(a["task_id"], "codex", "cli", "demo", "next")
        assert first == lab.command(a, "ack", message_id=reply["message_id"])
        lab.command(a, "resolve", 409, collaboration_id=cid, adoption=ref)
    before = bridge.build_prompt(lab.db, a).split("\n", 1)[0]
    assert "action:consume" in before and "action:resolve" not in before
    with pytest.raises(HTTPException):
        exchange.adoption_reference(lab.db, a, cid, ref)
    lab.command(a, "consume", artifact_id=aid)
    after = bridge.build_prompt(lab.db, a).split("\n", 1)[0]
    assert "action:consume" not in after and "action:resolve" in after
    for invalid in [{}, {**ref, "message_id": msg["message_id"]}, {**ref, "artifact_id": "other"},
                    {**ref, "other": True}]:
        with pytest.raises(HTTPException):
            exchange.adoption_reference(lab.db, a, cid, invalid)
    with pytest.raises(HTTPException):
        exchange.adoption_reference(lab.db, a, "other", ref)
    job = bridge.prepare(lab.db, a, "resolve", approved=True)
    answer = json.dumps({"action": "resolve", "collaboration_id": cid, "adoption": ref})
    record = dict(text=answer, native_session_id="s", receipt_sha256="3" * 64, native_run_ref="r",
                  usage={"status": "UNAVAILABLE"})
    bridge.finish(lab.db, a, job["run_id"], record, {"status": "CLEANED", "active": 0, "scratch_removed": True})
    result = bridge.apply_reply(a, job["run_id"])
    assert bridge.apply_reply(a, job["run_id"]) == result
    assert json.loads(result["adoption"]) == ref and result["closed_by"] == a["attempt_id"]
    assert result["adoption_kind"] == "ATTACHMENT"


def test_exact_single_json_action_wrapper_only():
    from adapters.executors.native import bridge
    action = {"action": "ack", "message_id": "target"}
    wrapped = "```json\n" + json.dumps(action, indent=2) + "\n```"
    assert bridge.parse_action(wrapped) == action
    for bad in ["preamble\n" + wrapped, wrapped + "\nafter", wrapped + "\n" + wrapped,
                wrapped[:-1], wrapped.replace('  "action":', '  "action": "ack", "action":'),
                wrapped.replace('"ack"', '"unknown"')]:
        with pytest.raises(ValueError):
            bridge.parse_action(bad)


def test_open_dialogue_only_advertises_ack_for_unread_messages(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "a"}, {"key": "b", "charter": {"network": "host_policy"}})
    a = lab.claim(p.tasks["a"], lab.cap("a"))
    b = bridge.claim(p.tasks["b"], "antigravity", "sdk", "demo", "initial")
    msg = lab.command(a, "send", topic="window", content="Exact range?", recipient_task_id=b["task_id"],
                      client_message_id="ask")
    before = bridge.build_prompt(lab.db, b).split("\n", 1)[0]
    assert "action:ack" in before and "read_at" in before and "<<<FILE>>>" not in before
    lab.command(b, "ack", message_id=msg["message_id"])
    after = bridge.build_prompt(lab.db, b).split("\n", 1)[0]
    assert "action:ack" not in after and "action:send" in after and "collaboration_id" in after
    assert "<<<FILE>>>" not in after


def test_native_consumes_only_accepted_attachment_and_rechecks_on_next_prompt(lab):
    from adapters.executors.native import bridge, runner
    p = lab.project({"key": "src"}, {"key": "a", "dependencies": ["src"]},
                    {"key": "b", "charter": {"network": "host_policy"}})
    content = "revision-file-20261212-8a6d"
    output = lab.submit(lab.claim(p.tasks["src"], lab.cap("src")), content)
    lab.review(output)
    aid = output["artifact_ids"][0]
    a = lab.claim(p.tasks["a"], lab.cap("a"))
    b = bridge.claim(p.tasks["b"], "claude-code", "demo/1", "demo", "initial")
    lab.command(a, "send", topic="handoff", content="use attached", artifact_id=aid,
                client_message_id="share", recipient_task_id=b["task_id"])
    job = bridge.prepare(lab.db, b, "run1", approved=True)
    assert content not in job["prompt"]
    reply = json.loads(wire("claude-code"))
    reply["result"] = json.dumps({"action": "consume", "artifact_id": aid})
    bridge.finish(lab.db, b, job["run_id"], runner.decode("claude-code", json.dumps(reply)),
                  {"status": "CLEANED", "active": 0, "scratch_removed": True})
    receipt = bridge.apply_reply(b, job["run_id"])
    assert receipt["artifact_id"] == aid and "content" not in receipt
    second = bridge.prepare(lab.db, b, "run2", approved=True)
    assert content in second["prompt"] and receipt["sha256"] in second["prompt"]
    assert "optional artifact_id" in second["prompt"].split("\n", 1)[0]
    assert "optional artifact_id" not in job["prompt"].split("\n", 1)[0]


def test_native_denies_unsupported_tools_and_ambiguous_process_exit(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "t", "charter": {"harness": "codex"}})
    order = bridge.claim(p.tasks["t"], "codex", "demo/1", "fixture-model", "key")
    with pytest.raises(HTTPException):
        bridge.prepare(lab.db, order, "a", approved=True)
    p = lab.project({"key": "t", "charter": {"harness": "codex", "network": "host_policy", "write": ["src"]}})
    order = bridge.claim(p.tasks["t"], "codex", "demo/1", "fixture-model", "key")
    job = bridge.prepare(lab.db, order, "a", approved=True)
    lab.post(f"/attempts/{order['attempt_id']}/cancel", {})
    bridge.finish(lab.db, order, job["run_id"], None, {"status": "UNAVAILABLE", "active": None})
    with pytest.raises(HTTPException):
        bridge.recover(lab.db, order["attempt_id"], "retry")
    lab.submit(order, status=409)


def test_native_mandate_cannot_be_downgraded_to_a_declared_session(lab):
    from adapters.executors.native import bridge
    p = lab.project({"key": "x", "charter": {"require_native_receipt": True,
                    "harness": "codex", "tools": ["text"], "network": "host_policy"}})
    lab.claim(p.tasks["x"], lab.cap("manual", "codex"), status=403)
    assert not lab.db.list("attempts")
    work = bridge.claim(p.tasks["x"], "codex", "fixture/1", "fixture", "first")
    assert work["task_input"]["native_booking"]
    lab.submit(work, status=409)


@pytest.mark.parametrize("started", [False, True])
def test_native_recovery_between_calls_or_before_first_start(lab, started):
    from adapters.executors.native import bridge, runner
    p = lab.project({"key": "a", "charter": {"network": "host_policy"}}, {"key": "b"})
    a = bridge.claim(p.tasks["a"], "claude-code", "fixture", "fixture", "original")
    aid = a["attempt_id"]
    if started:
        job = bridge.prepare(lab.db, a, "first", approved=True)
        raw = json.loads(wire("claude-code"))
        raw["result"] = json.dumps({"action": "send", "recipient_task_id": p.tasks["b"],
                                    "topic": "proof", "content": "which revision?"})
        bridge.finish(lab.db, a, job["run_id"], runner.decode("claude-code", json.dumps(raw)),
                      {"status": "CLEANED", "active": 0, "scratch_removed": True})
        bridge.apply_reply(a, job["run_id"])
        lab.command(a, "heartbeat", source_ref="alive")
        assert lab.db.get("attempts", aid)["reconciliation_status"] == "PENDING"
    stop = lab.post(f"/attempts/{aid}/cancel", {})
    if started:
        assert stop["cleanup_status"] == "CLEANED"
    else:
        assert stop["native_stop"] == "NOT_STARTED"
    receipt = bridge.recover(lab.db, aid, "follow")
    assert receipt == bridge.recover(lab.db, aid, "follow")
    assert bridge.claim(a["task_id"], "claude-code", "fixture", "fixture", "follow")["attempt_id"] != aid
    assert len(lab.db.list("attempts", "task_id", a["task_id"])) == 2
    lab.submit(a, status=409)


def test_real_process_cancellation_and_once_only_recovery(lab):
    from adapters.executors.native import bridge, supervision
    p = lab.project({"key": "worker", "charter": {"write": ["src"], "network": "host_policy"}})
    order = bridge.claim(p.tasks["worker"], "codex", "demo/1", "fixture-model", "first")
    aid = order["attempt_id"]
    job = bridge.prepare(lab.db, order, "run", approved=True)
    scratch = lab.tmp / "job"
    scratch.mkdir()
    script = ("import pathlib,subprocess,sys,time; "
              "p=subprocess.Popen([sys.executable,'-I','-c','import time;time.sleep(45)']); "
              "pathlib.Path('alive').write_text(str(p.pid)); time.sleep(45)")
    def run():
        return supervision.observe([sys.executable, "-I", "-c", script], scratch, aid,
             lambda: bridge.is_live(order, job["run_id"]), {}, timeout=15)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(run)
        for _ in range(300):
            if (scratch / "alive").exists() or pending.done():
                break
            time.sleep(0.025)
        if pending.done():
            raise AssertionError(pending.result())
        assert (scratch / "alive").is_file()
        child = int((scratch / "alive").read_text())
        lab.post(f"/attempts/{aid}/cancel", {})
        receipt = pending.result(timeout=12)
    print("REAL_PROCESS", receipt)
    assert receipt["status"] == "CLEANED" and receipt["active"] == 0
    assert child in receipt["members"] and receipt["pid"] in receipt["members"]
    assert receipt["termination"] == "REVOKED" and receipt["scratch_removed"] and not scratch.exists()
    bridge.finish(lab.db, order, job["run_id"], None, receipt)
    lab.submit(order, status=409)
    assert lab.db.get("attempts", aid)["cleanup_status"] == "CLEANED"
    actor = lab.cap("successor")
    receipt = bridge.recover(lab.db, aid, "recovery")
    assert receipt == bridge.recover(lab.db, aid, "recovery")
    lab.claim(order["task_id"], actor, key="wrong", status=409)
    successor = lab.claim(order["task_id"], actor, key="recovery")
    assert successor == lab.claim(order["task_id"], actor, key="recovery")
    assert successor["task_input"]["previous_attempt_id"] == aid
    with pytest.raises(HTTPException):
        bridge.recover(lab.db, aid, "different")
    assert len(lab.db.list("attempts")) == 2
    assert lab.db.get("attempts", successor["attempt_id"])["status"] == "RUNNING"
    lab.submit(order, status=409)
    lab.review(lab.submit(successor))


def test_owned_checkout_with_read_only_pack_is_reclaimed(lab):
    from adapters.executors.native import supervision
    scratch = lab.tmp / "readonly-job"
    scratch.mkdir()
    program = ("import pathlib,stat; p=pathlib.Path('pack.idx'); "
               "p.write_bytes(b'checkout'); p.chmod(stat.S_IREAD)")
    result = supervision.observe([sys.executable, "-I", "-c", program], scratch, "checkout",
                                 lambda: True, {}, timeout=15)
    assert result["termination"] == "EXITED" and result["active"] == 0
    assert result["scratch_removed"] and not scratch.exists()


def test_readonly_retry_never_changes_a_shared_file(lab):
    from adapters.executors.native import supervision
    base = lab.tmp / "owned"
    base.mkdir()
    other = lab.tmp / "other"
    other.write_text("not ours")
    linked = base / "other"
    os.link(other, linked)
    before = other.stat().st_mode
    try:
        other.chmod(0o400)
        readonly = other.stat().st_mode
        assert not supervision.unlock_owned(base, linked)
        assert not supervision.unlock_owned(base, other)
        assert other.stat().st_mode == readonly and other.read_text() == "not ours"
    finally:
        other.chmod(before)


def test_wire_errors_never_synthesise_provider_usage():
    from adapters.executors.native import runner
    with pytest.raises(ValueError):
        runner.decode("codex", wire("codex").splitlines()[0])
    for payload in ({"is_error": True}, {"subtype": "error_max_turns"}):
        with pytest.raises(ValueError):
            runner.decode("claude-code", json.dumps({**json.loads(wire("claude-code")), **payload}))
    data = json.loads(wire("claude-code"))
    data.pop("usage")
    assert runner.decode("claude-code", json.dumps(data))["usage"] == {"status": "UNAVAILABLE"}
    with pytest.raises(ValueError):
        runner.command("anything", Path(sys.executable), "model")
    code = runner.command("codex", Path(sys.executable), "model")
    assert "read-only" in code and "--ephemeral" in code and "--ignore-user-config" in code
    claude = runner.command("claude-code", Path(sys.executable), "model")
    assert claude[claude.index("--tools") + 1] == "" and "--strict-mcp-config" in claude
    assert "--bare" in claude and "--disable-slash-commands" in claude


def test_antigravity_budget_includes_thinking_without_fabricating_usage():
    from types import SimpleNamespace
    from adapters.executors.native import runner
    usage = SimpleNamespace(prompt_token_count=30, total_token_count=56, candidates_token_count=20)
    assert runner.gemini_usage(usage) == {"input_tokens": 30, "output_tokens": 26}
    assert runner.gemini_usage(None) == {}
    usage.total_token_count = 27
    assert runner.gemini_usage(usage) == {}


def test_one_project_three_protocols_revision_and_independent_repair(lab):
    """Protocol exercise only. Each reply below is a fixture, not a live provider call."""
    from adapters.executors.native import bridge, runner
    from services.control_plane.governance import release_request, release
    def spec(key, vendor, dependencies):
        return {"key": key, "dependencies": dependencies,
                "charter": {"network": "host_policy", "harness": vendor, "tools": ["text"]}}
    p = lab.project(spec("spec", "antigravity", []), spec("ui", "claude-code", ["spec"]),
                    spec("api", "codex", ["spec"]), spec("revision", "antigravity", ["spec"]))
    def run(key, vendor, state, content, supersedes=None):
        order = bridge.claim(p.tasks[key], vendor, "fixture/1", "offline", state)
        job = bridge.prepare(lab.db, order, state, approved=True)
        instructions = job["prompt"].split("\n", 1)[0]
        assert ('"supersedes"' in instructions) == bool(order["upstream_artifacts"])
        if key != "spec":
            assert "calculate the digest over file bytes" in job["prompt"]
        raw = wire(vendor, sid=vendor + "-" + state, artifact=content)
        if supersedes:
            body = json.loads(raw)
            body["text"] = json.dumps({**json.loads(body["text"]), "supersedes": supersedes})
            raw = json.dumps(body)
        bridge.finish(lab.db, order, job["run_id"], runner.decode(vendor, raw),
                      {"status": "CLEANED", "active": 0, "scratch_removed": True})
        result = bridge.apply_reply(order, job["run_id"])
        assert bridge.apply_reply(order, job["run_id"]) == result
        assert result["native_receipts"][0]["mode"] == "OFFLINE"
        return order, result
    spec_order, first = run("spec", "antigravity", "one", "calculate the digest over file bytes")
    lab.review(first)
    old = first["artifact_ids"][0]
    decision = release_request(lab.db, old)
    lab.post(f"/api/v1/decisions/{decision['decision_id']}/approve", {})
    gid = lab.post("/api/v1/permissions/grants", {"decision_id": decision["decision_id"],
                   "node_id": spec_order["node_id"]})["grant_id"]
    _, ui = run("ui", "claude-code", "draft", "compare a filename")
    blocked = lab.review(ui, verdict="CHANGES_REQUESTED")
    _, api = run("api", "codex", "server", "compare sha256")
    lab.review(api)
    _, newer = run("revision", "antigravity", "two", "hash incoming bytes and display the version", old)
    lab.review(newer)
    new = newer["artifact_ids"][0]
    assert lab.db.get("artifacts", new)["supersedes"] == old
    with pytest.raises(HTTPException):
        release(lab.db, new, gid)
    assert not lab.db.list("settings", "kind", "isolated_release")
    fixed, result = run("ui", "claude-code", "repair", "compare file bytes")
    assert fixed["task_input"]["previous_attempt_id"] == ui["attempt_id"]
    assert fixed["attempt_id"] != ui["attempt_id"]
    assert fixed["task_input"]["prior_review"]["conclusion"] == "UNVERIFIED"
    assert lab.db.get("reviews", blocked["review_id"])["attempt_id"] == ui["attempt_id"]
    assert lab.db.get("artifacts", ui["artifact_ids"][0])["attempt_id"] == ui["attempt_id"]
    assert result["inputs"][0]["artifact_id"] == old
    lab.review(result)
    assert lab.db.get("projects", p.id)["status"] == "COMPLETED"
