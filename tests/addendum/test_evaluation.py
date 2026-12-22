"""#7 — derive observations from accepted Kernel receipts, never from model prose."""
import pytest

from services.evaluation.kernel import capture, metrics


def observed(inputs, outputs):
    return {"status": "OBSERVED", "input_tokens": inputs, "output_tokens": outputs,
            "source_ref": "SYNTHETIC_PRIVATE_MARKER"}


def test_retry_is_one_task_and_two_attempts(lab):
    project = lab.project({"key": "job"})
    worker = lab.cap("SYNTHETIC_PRIVATE_MARKER")
    charges = {}
    for n, (inputs, outputs) in enumerate(((100, 20), (60, 10))):
        order = lab.claim(project.tasks["job"], worker, key=f"claim-{n}")
        saved = lab.submit(order, "SYNTHETIC_PRIVATE_MARKER", usage=observed(inputs, outputs))
        assert lab.submit(order, "SYNTHETIC_PRIVATE_MARKER", usage=observed(inputs, outputs)) == saved
        lab.review(saved, verdict="PASSED" if n else "CHANGES_REQUESTED")
        charges[order["attempt_id"]] = {"billed_micros": 0, "cached_input_tokens": 0}
    sample = capture(lab.db, project.id, charges)
    assert sample == capture(lab.db, project.id, charges)
    assert "SYNTHETIC_PRIVATE_MARKER" not in sample.model_dump_json()
    for value in (project.id, order["attempt_id"], project.tasks["job"]):
        assert value not in sample.model_dump_json()
    scores = metrics(sample)
    assert (scores["tasks"], scores["attempts"], scores["rework"]) == (1, 2, 1)
    assert (scores["first_pass"], scores["final_pass"]) == (0, 1)
    assert (scores["input_tokens"], scores["output_tokens"]) == (160, 30)
    assert scores["billed_micros"] == 0 and scores["unsettled"] == 0
    assert scores["evidence_complete"] == 1
    assert scores["elapsed_ms"] >= 0
    assert metrics(capture(lab.db, project.id))["billed_micros"] is None
    assert metrics(capture(lab.db, project.id))["unsettled"] == 2
    with pytest.raises(ValueError):
        capture(lab.db, lab.project({"key": "job"}).id, charges)


def test_unknown_cancel_and_scoping(lab):
    samples = []
    for _ in range(2):
        project = lab.project({"key": "job"})
        order = lab.claim(project.tasks["job"], lab.cap("x"))
        lab.post(f"/attempts/{order['attempt_id']}/cancel", {"reason": "SYNTHETIC_PRIVATE_MARKER"})
        run = capture(lab.db, project.id)
        assert run.attempts[0].status == "CANCELLED"
        assert metrics(run)["input_tokens"] is None
        assert metrics(run)["final_pass"] == 0
        assert "SYNTHETIC_PRIVATE_MARKER" not in run.model_dump_json()
        samples.append(run)
    assert samples[0].project != samples[1].project


def test_incomplete_evidence_and_tamper_fail_closed(lab):
    project = lab.project({"key": "alpha"})
    order = lab.claim(project.tasks["alpha"], lab.cap("worker"))
    saved = lab.submit(order, usage=observed(2, 3))
    lab.review(saved)
    sample = capture(lab.db, project.id)
    assert metrics(sample)["final_pass"] == 1
    for bad in [dict(sample.model_dump(), text="leak"), dict(sample.model_dump(), attempts=[])]:
        with pytest.raises(ValueError):
            type(sample).model_validate(bad)
    with lab.db.connect() as conn:
        conn.execute("DELETE FROM evidence WHERE id=?", (saved["evidence_ids"][0],))
    assert metrics(capture(lab.db, project.id))["evidence_complete"] == 0
    assert metrics(capture(lab.db, project.id))["final_pass"] == 0


def test_parallel_time_and_receipts_only(lab):
    project = lab.project({"key": "one"}, {"key": "two"})
    orders = [lab.claim(task, lab.cap(name)) for name, task in project.tasks.items()]
    for order in orders:
        event = {"event_id": "SYNTHETIC_PRIVATE_MARKER", "entity_id": "private",
                 "type": "TOOL_RESULT", "payload": {"secret_detail": "SYNTHETIC_PRIVATE_MARKER"}}
        result = lab.submit(order, usage=observed(5, 2), events=[event])
        lab.review(result)
    sample = capture(lab.db, project.id)
    score = metrics(sample)
    assert score["tasks"] == 2 and score["final_pass"] == 1
    assert score["elapsed_ms"] == (sample.end_us - sample.start_us) / 1000
    assert score["elapsed_ms"] < sum(a.end_us - a.start_us for a in sample.attempts) / 1000
    assert score["input_tokens"] == 10
    assert all([s.kind for s in a.steps] == ["claim", "tool", "submit", "review", "done"]
               for a in sample.attempts)
    assert "SYNTHETIC_PRIVATE_MARKER" not in sample.model_dump_json()
    with pytest.raises(ValueError):
        sample.__class__.model_validate(dict(sample.model_dump(), attempts=[sample.attempts[0]] * 2))
    with pytest.raises(ValueError):
        capture(lab.db, project.id, {orders[0]["attempt_id"]: {"billed_micros": -2}})


def test_no_phantom_pass_on_partial_or_corrupt_usage(lab):
    project = lab.project({"key": "one"}, {"key": "unclaimed"})
    order = lab.claim(project.tasks["one"], lab.cap("worker"))
    saved = lab.submit(order, usage=observed(1, 3))
    lab.review(saved)
    assert not metrics(capture(lab.db, project.id))["final_pass"]
    lab.db.update("attempts", order["attempt_id"], {"usage": observed(2, 6)})
    with pytest.raises(ValueError, match="usage"):
        capture(lab.db, project.id)


def test_no_mapping_missing_original_traces(lab):
    project = lab.project({"key": "one"})
    order = lab.claim(project.tasks["one"], lab.cap("worker"))
    saved = lab.submit(order, usage=observed(1, 3))
    approved = lab.review(saved)
    lab.db.update("reviews", approved["review_id"], {"trace_id": None})
    with pytest.raises(ValueError, match="trace"):
        capture(lab.db, project.id)
