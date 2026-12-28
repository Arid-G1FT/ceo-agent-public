"""A chat may show one expressly requested, current, independently reviewed text."""
from pathlib import Path

import pytest
from fastapi import HTTPException

from services.control_plane import windows_consent
from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, ident, observed
from tests.v2_kernel.test_host_native_dispatch import plan as file_plan
from tests.v2_kernel.test_task_excerpts import plan, register


def finish(client, pid, tmp_path, key, *, conclusion="PASSED", sibling=None, worker_tools=("text",)):
    def next_seat(phase):
        cmd = dispatch(client, pid, tmp_path, key=key + phase).json()
        assert cmd["phase"] == phase
        observed(client, pid, cmd)
        cap = declare(client, cmd["child_id"], worker_tools if phase == "worker" else ("text",))
        return cmd, cap

    worker, cap = next_seat("worker")
    order = claim(client, worker, cap, worker["child_id"], worker["dispatch_id"]).json()
    text = f"{key} 正文  \r\n第二行 & <b>原样</b>。\n"
    submission = result(order)
    submission.update(summary="仅报告已提交", artifacts=[{"name": "同名.txt", "content": text}],
                      evidence=[{"artifact_index": 0, "statement": "完整原文已提交"}])
    if sibling:
        submission["artifacts"].append({"name": "同名.txt", "content": sibling})
        submission["evidence"].append({"artifact_index": 1, "statement": "第二件也已提交"})
    saved = client.post("/api/v2/host/results", json=submission)
    assert saved.status_code == 201
    posted = saved.json()
    if conclusion:
        check, _ = next_seat("reviewer")
        assert {item["content"] for item in check["review"]["artifacts"]} == ({text, sibling} if sibling else {text})
        review = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json={
            "identity": ident(check["child_id"]), "conclusion": conclusion,
            "evidence_refs": posted["evidence_ids"], "trace_id": "read-original",
            "idempotency_key": check["dispatch_id"]})
        assert review.status_code == 201, review.text
    return {"identity": ident("root"), "task_id": worker["task_id"],
            "artifact_id": posted["artifact_ids"][0], "version": "1"}, text


@pytest.fixture
def project(client, monkeypatch):
    pid, _ = register(client)
    assert client.post(f"/api/v2/host/projects/{pid}/plan", json=plan(client)).status_code == 201
    seen = []
    # Only the installed local service supplies the pin. No request can supply consent.
    client.app.state.chat_consent_sha = "a" * 64
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: seen.append(args))
    return pid, f"/api/v2/host/projects/{pid}/chat-final", seen


def show(wanted, preview):
    return {**wanted, "show": {"proof": preview["proof"], "code": "BE52D91A"}}


def test_chat_final_exact_after_completion_no_redispatch(client, project, tmp_path):
    pid, url, seen = project
    first, original = finish(client, pid, tmp_path, "一")
    second, other = finish(client, pid, tmp_path, "二")
    db = Store()
    assert db.get("projects", pid)["status"] == "COMPLETED"
    state = db.audit(pid)
    peek = client.post(url, json=first)
    assert peek.status_code == 200, peek.text
    assert not seen and "正文" not in peek.text and peek.json()["name"] == "同名.txt"
    request = show(first, peek.json())
    shown = client.post(url, json=request)
    assert shown.status_code == 200 and shown.json()["content"] == original
    assert set(shown.json()) == {"content", "proof"} and shown.headers["cache-control"] == "no-store"
    assert len(seen) == 1 and seen[0][1] == "a" * 64
    details = seen[0][-1]
    assert all(term in details for term in ("当前聊天", "全文", "同名.txt", "BE52D91A", first["artifact_id"]))
    assert "第二行" not in details and second["artifact_id"] not in details
    assert client.post(url, json=show(second, peek.json())).status_code == 409
    assert len(seen) == 1
    new = client.post(url, json=second).json()
    assert client.post(url, json=show(second, new)).json()["content"] == other
    after = db.audit(pid)
    # Each export has a fresh timestamp. Compare every persisted field.
    assert len(seen) == 2 and after == {**state, "exported_at": after["exported_at"]}
    assert dispatch(client, pid, tmp_path, key="more").status_code == 409


def test_same_task_same_name_same_version_select_by_original(client, project, tmp_path):
    pid, url, seen = project
    other = "同名的另一份原件"
    item, text = finish(client, pid, tmp_path, "首件", sibling=other)
    db = Store()
    attempt = db.get("attempts", db.get("tasks", item["task_id"])["attempt_ids"][-1])
    aid, bid = attempt["artifact_ids"]
    assert aid == item["artifact_id"] and aid != bid
    second = {**item, "artifact_id": bid}
    first_offer = client.post(url, json=item).json()
    second_offer = client.post(url, json=second).json()
    assert first_offer == {**second_offer, "proof": first_offer["proof"]}
    assert first_offer["proof"] != second_offer["proof"]
    assert client.post(url, json=show(second, first_offer)).status_code == 409
    assert not seen
    for selected, preview, expected in [(item, first_offer, text), (second, second_offer, other)]:
        response = client.post(url, json=show(selected, preview))
        assert response.json()["content"] == expected
        assert selected["artifact_id"] in seen[-1][-1] and "BE52D91A" in seen[-1][-2]
    assert len(seen) == 2


def test_file_capable_task_returns_only_the_reviewed_text(client, tmp_path, monkeypatch):
    pid, _ = file_plan(client, tmp_path, declare(client, "root"))
    seen = []
    client.app.state.chat_consent_sha = "a" * 64
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: seen.append(args))
    item, text = finish(client, pid, tmp_path, "定稿", worker_tools=("text", "files"))
    (tmp_path / "proof.txt").write_text("工作区内容不能替代已交原件", encoding="utf8")
    url = f"/api/v2/host/projects/{pid}/chat-final"
    offer = client.post(url, json=item).json()
    assert not seen and "content" not in offer
    assert client.post(url, json=show(item, offer)).json()["content"] == text
    assert len(seen) == 1


def test_chat_final_no_self_approval_or_confused_deputy(client, project, tmp_path, monkeypatch):
    pid, url, seen = project
    item, _ = finish(client, pid, tmp_path, "一个")
    peek = client.post(url, json=item)
    assert peek.status_code == 200
    request = show(item, peek.json())
    for changed in (dict(identity=ident("another")), dict(identity=ident("ceo-l1-worker")),
                    dict(version="2"), dict(approved=True), dict(consent_sha="a" * 64),
                    dict(show={"proof": peek.json()["proof"], "code": "text\nnew"}),
                    dict(task_id=pid), dict(artifact_id=pid)):
        denied = client.post(url, json={**request, **changed})
        assert denied.status_code in (403, 404, 409, 422) and "第二行" not in denied.text
    assert client.post(url, json=request, headers={"Origin": "http://127.0.0.1"}).status_code == 403
    assert not seen

    def decline(*args):
        seen.append(args)
        raise HTTPException(422, "cancelled")

    monkeypatch.setattr(windows_consent, "_confirm", decline)
    for _ in range(2):
        denied = client.post(url, json=request)
        assert denied.status_code == 422 and "第二行" not in denied.text
    assert len(seen) == 2
    del client.app.state.chat_consent_sha
    assert client.post(url, json=request).status_code == 403
    assert len(seen) == 2


@pytest.mark.parametrize("conclusion", [None, "UNVERIFIED"])
def test_chat_final_requires_independent_pass(client, project, tmp_path, conclusion):
    pid, url, seen = project
    item, _ = finish(client, pid, tmp_path, "未验收", conclusion=conclusion)
    assert client.post(url, json=item).status_code == 409
    assert not seen


@pytest.mark.parametrize("fault", ["attempt", "rework", "version", "review", "evidence", "scope",
                                   "newer", "paused", "corrupt", "missing"])
def test_chat_final_rechecks_after_owner_prompt(client, project, tmp_path, monkeypatch, fault):
    pid, url, seen = project
    item, _ = finish(client, pid, tmp_path, "变更")
    preview = client.post(url, json=item)
    assert preview.status_code == 200
    db = Store()
    aid, tid = item["artifact_id"], item["task_id"]
    artifact = db.get("artifacts", aid)
    attempt = db.get("attempts", artifact["attempt_id"])
    rid = attempt["review_id"]

    def change(*args):
        seen.append(args)
        if fault == "attempt":
            db.update("tasks", tid, {"attempt_ids": [attempt["attempt_id"], "later"]})
        elif fault == "rework":
            db.insert("settings", {"setting_id": "reopened", "native_dispatch_project": pid,
                                   "rework": {"attempt_id": attempt["attempt_id"]}})
        elif fault == "version":
            db.insert("artifacts", {**artifact, "artifact_id": "new", "version": "2"})
            db.update("attempts", attempt["attempt_id"], {"artifact_ids": ["new"]})
        elif fault == "review":
            db.update("host_reviews", rid, {"artifact_stamps": {}})
        elif fault == "evidence":
            db.update("evidence", attempt["evidence_ids"][0], {"statement": "changed"})
        elif fault == "scope":
            db.update("projects", pid, {"goal": "scope replaced"})
        elif fault == "newer":
            db.insert("artifacts", {**artifact, "artifact_id": "replacement", "logical_artifact_id": aid,
                                    "version": "2", "supersedes": aid})
        elif fault == "paused":
            db.update("projects", pid, {"status": "PAUSED"})
        elif fault == "corrupt":
            Path(artifact["storage_path"]).write_text("changed", encoding="utf8")
        else:
            Path(artifact["storage_path"]).unlink()

    monkeypatch.setattr(windows_consent, "_confirm", change)
    denied = client.post(url, json=show(item, preview.json()))
    assert len(seen) == 1
    assert denied.status_code in (403, 404, 409) and "第二行" not in denied.text
