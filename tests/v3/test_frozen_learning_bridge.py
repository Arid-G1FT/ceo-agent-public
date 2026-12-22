"""Public synthetic corpus. Host API/SQLite are real; host identities and inputs are fixtures."""
import json
from pathlib import Path

import pytest

from services.control_plane import learning_bridge as bridge
from services.control_plane import learning
from services.control_plane.store import Store
from tests.test_wp06_wp09_domains import client, project, evaluation_suite
from tests.v2_kernel.test_host import capability, identity, result


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "learning" / "public-cleaning-v1.json"


def packet():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_cli_scores_frozen_same_inputs_and_leaves_database_unopened(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "must-not-create"
    monkeypatch.setenv("CEO_AGENT_DB", str(db_path))
    expected = [11, 12, 12]
    for _ in range(2):
        assert bridge.main(["score", str(EXAMPLE)]) == 0
        row = json.loads(capsys.readouterr().out)
        assert [row[k] for k in ("passed_before", "passed_after", "total")] == expected
        assert row["status"] == "NOT_PROMOTED"
        assert row["independent_before"] == row["independent_after"] == row["independent_total"] == 3
        assert row["production_effect"] == "UNKNOWN" and row["custodian_blind_holdout"] == "NOT_RUN"
    assert not db_path.exists()


@pytest.mark.parametrize("damage", ["missing", "heldout", "unsafe", "secret", "unknown_version"])
def test_invalid_inputs_do_not_become_candidates(damage):
    p = packet()
    if damage == "missing":
        p["development_inputs"] = []
    elif damage == "heldout":
        p["development_inputs"] = [bridge.HOLDOUT[1]["input"], p["development_inputs"][1]]
    elif damage == "unsafe":
        p["steps"] = ["edit_permissions"]
    elif damage == "secret":
        p["development_inputs"] = [[{"private-note": "not a corpus field"}]]
    else:
        p["format"] = "unknown"
    with pytest.raises(ValueError):
        bridge.score(p, learning.STABLE_STEPS)


def test_only_gain_is_dev_derivative_not_independent(monkeypatch):
    p = packet()
    assert bridge.families([{"name": None, "row": 1}]) == bridge.families([{"name": None, "row": 71}])
    assert bridge.families([{"name": None, "row": 1}]) == bridge.families([{}])
    only = [{"kind": "failure", "input": [{"name": None, "row": 71}], "expected_error": "missing:name"}]
    monkeypatch.setattr(bridge, "HOLDOUT", only)
    report = bridge.score(p, learning.STABLE_STEPS)
    assert report["passed_after"] == report["passed_before"] + 1
    assert report["status"] == "INSUFFICIENT_INDEPENDENT_CASES"
    assert report["independent_total"] == 0


def test_group_distinct_gain_positive_control_vs_deliberately_weak_comparator():
    report = bridge.score(packet(), ["trim_names", "require_name"])
    assert report["independent_after"] > report["independent_before"]
    assert report["status"] == "IMPROVED_ON_FIXTURE"  # Not the actual builtin baseline.


def claim(client, cap, task):
    answer = client.post(f"/api/v2/host/tasks/{task['task_id']}/claim", json={
        "identity": identity(), "capability_id": cap["capability_id"], "idempotency_key": task["task_id"]})
    assert answer.status_code == 201, answer.text
    return answer.json()


def review(client, order, name, obj, verdict="PASSED"):
    msg = result(order)
    msg["artifacts"] = [{"name": name, "content": json.dumps(obj), "content_type": "application/json"}]
    saved = client.post("/api/v2/host/results", json=msg)
    assert saved.status_code == 201, saved.text
    checked = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json={
        "identity": identity("reviewer"), "evidence_refs": saved.json()["evidence_ids"], "conclusion": verdict,
        "trace_id": "review", "idempotency_key": "review"})
    assert checked.status_code == 201, checked.text
    return checked.json()["review_id"]


def project_fixture(client, monkeypatch, p):
    pid = project(client)["project_id"]
    Store().update("projects", pid, {"metadata": {"playbook_asset_key": bridge.ASSET}})
    monkeypatch.setenv("CEO_AGENT_LEARNING_IMPORT_PROJECT", pid)
    cap = capability(client)
    capability(client, "reviewer")
    descriptions = ["source", "source", "old", '[{"name":null,"row":32}]', "delivery", "failed",
                    "next", '[{"name":" Demo "}]', '[{"name":" Demo "}]', "Only input: [{name:' Demo '}]"]
    def task(i, desc):
        if desc.startswith("["):
            desc = json.dumps({"schema": "customer-cleaning/input-v1", "rows": json.loads(desc)})
        return {"title": f"row fixture {i}", "description": desc}
    repl = client.post(f"/api/v1/projects/{pid}/plan", json={
        "complex": True, "tasks": [task(i, desc) for i, desc in enumerate(descriptions)]})
    assert repl.status_code == 201, repl.text
    tasks = repl.json()["tasks"]
    source = [review(client, claim(client, cap, task), bridge.ARTIFACT, p) for task in tasks[:2]]
    return pid, cap, tasks, source


def test_real_kernel_claim_apply_review_roll_forward_then_rollback(client, monkeypatch, tmp_path, capsys):
    p = packet()
    pid, cap, tasks, refs = project_fixture(client, monkeypatch, p)
    previous = claim(client, cap, tasks[2])
    assert bridge.main(["promote", pid, str(EXAMPLE), *refs]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "NOT_PROMOTED"
    assert not Store().list("playbooks") and not Store().list("learning_candidates")
    # Independently exercise observation on a previously published version using the existing Kernel API.
    # This separately seeded test is NOT a claim that frozen v1 promoted or a real deployment occurred.
    selected = client.post("/api/v1/learning/candidates", json={"project_id": pid,
        "source_refs": [{"type": "review", "id": rid} for rid in refs], "proposed_steps": p["steps"],
        "title": "Existing published playbook for consumer test"})
    assert selected.status_code == 201, selected.text
    cid = selected.json()["candidate_id"]
    suite = evaluation_suite(client, pid)
    res = client.post(f"/api/v1/learning/candidates/{cid}/evaluate", json={"suite_id": suite["suite_id"]})
    assert res.status_code == 201 and res.json()["status"] == "PASSED"
    pub = client.post(f"/api/v1/learning/candidates/{cid}/publish", json={})
    assert pub.status_code == 200 and pub.json()["status"] == "PUBLISHED"
    second_try = bridge.promote(pid, p, refs)
    assert second_try["status"] == "NOT_PROMOTED"
    assert len(Store().list("playbooks")) == 1
    assert previous["playbook"]["playbook_id"] is None
    order = claim(client, cap, tasks[3])
    order_file, rows_file = tmp_path / "order.json", tmp_path / "rows.json"
    order_file.write_text(json.dumps(order), encoding="utf-8")
    rows_file.write_text('[{"name":null,"row":32}]', encoding="utf-8")
    assert bridge.main(["apply", str(order_file), str(rows_file)]) == 0
    computed = json.loads(capsys.readouterr().out)
    assert computed["outcome"] == {"error": "missing:name"}
    rid = review(client, order, "learning-application.json", computed)
    assert bridge.main(["observe", pid, cid, rid]) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed["adoption"] == "REVIEWED_REPLAY_MATCH" and observed["review"] == "PASSED"
    assert observed["receipt_hash"] and observed == bridge.observe(pid, cid, rid)

    same_output = claim(client, cap, tasks[7])
    ordinary = bridge.apply_order(same_output, [{"name": " Demo "}])
    other_review = review(client, same_output, "learning-application.json", ordinary)
    assert bridge.observe(pid, cid, other_review)["adoption"] == "INDETERMINATE_SAME_OUTPUT"

    # Attack the evidence, not the review verdict: the real plan authorizes a padded valid name.
    # Even a passing independent review cannot bind a DIFFERENT worker-supplied null input to that plan.
    for i in (8, 9):
        substituted = claim(client, cap, tasks[i])
        wrong_rows = [{"name": None, "row": 32}]
        with pytest.raises(ValueError):
            bridge.apply_order(substituted, wrong_rows)
        fake_order = {**substituted, "task_input": {"description": json.dumps({
            "schema": "customer-cleaning/input-v1", "rows": wrong_rows})}}
        forged = bridge.apply_order(fake_order, wrong_rows)
        wrong_review = review(client, substituted, "learning-application.json", forged)
        invalid = bridge.observe(pid, cid, wrong_review)
        assert invalid["adoption"] == "UNKNOWN" and invalid["receipt_hash"] is None
        assert invalid["review"] == "PASSED" and not invalid["rollback"]

    pinned_only = claim(client, cap, tasks[4])
    rid2 = review(client, pinned_only, "delivery.json", {"delivered": True})
    assert bridge.observe(pid, cid, rid2)["adoption"] == "UNKNOWN"
    bad = claim(client, cap, tasks[5])
    rid3 = review(client, bad, "learning-application.json", computed, "UNVERIFIED")  # wrong attempt
    rolled = bridge.observe(pid, cid, rid3)
    assert rolled["adoption"] == "UNKNOWN" and rolled["rollback"]
    assert Store().get("host_work_orders", order["attempt_id"])["order"] == order
    assert claim(client, cap, tasks[6])["playbook"]["playbook_id"] is None


@pytest.mark.parametrize("case", ["scope", "off", "same", "unrelated", "tie", "regression"])
def test_no_out_of_scope_unjustified_or_ineffective_publication(client, monkeypatch, case):
    p = packet()
    if case == "tie":
        p["steps"] = learning.STABLE_STEPS
    if case == "regression":
        p["steps"] = ["trim_names"]
    pid, cap, tasks, refs = project_fixture(client, monkeypatch, p)
    if case == "off":
        monkeypatch.delenv("CEO_AGENT_LEARNING_IMPORT_PROJECT")
    if case == "scope":
        other = project(client, "other")["project_id"]
        Store().update("projects", other, {"metadata": {"playbook_asset_key": bridge.ASSET}})
        monkeypatch.setenv("CEO_AGENT_LEARNING_IMPORT_PROJECT", other)
        pid = other
    if case == "same":
        refs[1] = refs[0]
    if case == "unrelated":
        refs[1] = review(client, claim(client, cap, tasks[2]), "unrelated.json", {"accepted": True})
    if case in ("tie", "regression"):
        assert bridge.promote(pid, p, refs)["status"] == "NOT_PROMOTED"
    else:
        from fastapi import HTTPException
        with pytest.raises((HTTPException, ValueError)):
            bridge.promote(pid, p, refs)
    assert not Store().list("playbooks")
    assert not Store().list("learning_candidates")
