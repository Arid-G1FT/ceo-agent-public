import json

import pytest

from services.evaluation.phoenix import spans, projection, publish
from services.evaluation.suite import execute, save, compare


def test_trial_trace_has_only_metered_direct_model_work():
    from types import SimpleNamespace
    from services.evaluation.trial import Call, Trace
    from services.evaluation.suite import Context
    call = Call(ref="3" * 64, op="explore0.0", input_tokens=120, output_tokens=24, cash_micros=0,
                start_us=30, end_us=80)
    sample = Trace(project="a" * 32, calls=[call], start_us=30, end_us=80)
    ctx = Context(strategy="C", common_baseline="b" * 64, reason="GAP", cost_owner="PLANNING",
                  score_version="innovation-v1", evidence="VERIFIED")
    row = SimpleNamespace(case="retry", repeat=1, sample=sample, context=ctx, trace_id="c" * 32,
                          scores={"final_pass": 1})
    exp = SimpleNamespace(key="d" * 32, dataset_hash="e" * 64, model="local")
    root, model = spans(exp, row)
    assert model["parent"] == root["id"] and model["name"] == "explore0.0"
    assert model["attributes"]["openinference.span.kind"] == "LLM"
    assert model["attributes"]["llm.token_count.total"] == 144
    assert "llm.token_count.total" not in root["attributes"]
    assert call.ref not in json.dumps([root, model])


def test_unverified_study_cannot_reach_phoenix(tmp_path, monkeypatch):
    (tmp_path / "results.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("services.evaluation.phoenix.request", lambda *a, **kw: pytest.fail("unexpected send"))
    with pytest.raises((KeyError, ValueError)):
        publish(tmp_path, 16006, study=True)


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    return execute(tmp_path_factory.mktemp("px"))


def test_trace_follows_observed_steps(runs):
    base, candidate = runs
    rows = {r.case: r for r in candidate.rows}
    trace = spans(candidate, rows["retry"])
    assert trace == spans(candidate, rows["retry"])
    assert not {s["id"] for s in trace} & {s["id"] for s in spans(base, base.rows[1])}
    assert [s["name"] for s in trace] == [
        "sample", "attempt", "claim", "submit", "return", "attempt", "claim", "submit", "review", "done"]
    assert sum(s["attributes"].get("llm.token_count.prompt", 0) for s in trace) == 160
    assert sum(s["attributes"].get("llm.token_count.completion", 0) for s in trace) == 30
    assert trace[1]["parent"] == trace[5]["parent"] == trace[0]["id"]
    assert trace[4]["parent"] != trace[6]["parent"]
    assert all(s["end"] >= s["start"] for s in trace)
    assert projection(rows["pending"])["scores"]["billed_micros"] is None
    assert "SYNTHETIC_PRIVATE_MARKER" not in json.dumps(trace)
    assert [s["name"] for s in spans(candidate, rows["cancel"])] == ["sample", "attempt", "claim", "cancel"]
    assert [s["name"] for s in spans(candidate, rows["timeout"])] == ["sample", "attempt", "claim", "timeout", "submit"]


def test_disconnected_export_does_not_change_scores(runs, tmp_path, monkeypatch):
    base, candidate = runs
    result = compare(*runs)
    for exp in runs:
        save(tmp_path / f"{exp.arm}.json", exp.model_dump())
    save(tmp_path / "comparison.json", result)
    before = {p: p.read_bytes() for p in tmp_path.glob("*")}

    def down(*_, **__):
        raise ConnectionRefusedError

    monkeypatch.setattr("services.evaluation.phoenix.request", down)
    with pytest.raises(ConnectionRefusedError):
        publish(tmp_path, 16006)
    assert before == {p: p.read_bytes() for p in tmp_path.glob("*")}
    assert result["passed"]


def test_no_arbitrary_scores_or_untested_payloads_exported(runs, tmp_path, monkeypatch):
    base, candidate = (arm.model_copy(deep=True) for arm in runs)
    candidate.rows[0].scores["SYNTHETIC_PRIVATE_MARKER"] = 42
    for exp in (base, candidate):
        save(tmp_path / f"{exp.arm}.json", exp.model_dump())
    save(tmp_path / "comparison.json", compare(base, candidate))
    monkeypatch.setattr("services.evaluation.phoenix.request", lambda *a, **kw: pytest.fail("unexpected export"))
    with pytest.raises(ValueError):
        publish(tmp_path, 16006)


def test_span_readback_must_match_usage_and_privacy():
    from services.evaluation.phoenix import iso, verify_span

    record = {"id": "f" * 16, "parent": "", "name": "attempt", "start": 100, "end": 200, "error": False,
              "attributes": {"ceoa.task": "a", "llm.token_count.prompt": 100}}
    obs = {"name": "attempt", "parent_id": None, "status_code": "OK",
           "start_time": iso(100), "end_time": iso(200), "attributes": {
        "ceoa": {"task": "a"}, "llm": {"token_count": {"prompt": 100}}}}
    verify_span(record, obs)
    obs["attributes"]["llm"]["token_count"]["prompt"] = 200
    with pytest.raises(ValueError):
        verify_span(record, obs)


@pytest.mark.parametrize("fault", ["clock", "invented_usage", "status"])
def test_unknown_spans_cannot_inherit_tokens_or_lose_errors(fault):
    from services.evaluation.phoenix import iso, verify_span
    step = {"attributes": {"openinference.span.kind": "CHAIN"}, "error": True, "start": 0, "end": 50}
    observed = {"attributes": {}, "span_kind": "CHAIN", "status_code": "ERROR",
                "start_time": iso(0), "end_time": iso(50)}
    verify_span(step, observed)
    if fault == "clock":
        observed["end_time"] = iso(500)
    elif fault == "invented_usage":
        observed["attributes"]["llm.token_count.prompt"] = 0
    elif fault == "status":
        observed["status_code"] = "OK"
    with pytest.raises(ValueError):
        verify_span(step, observed)


def test_public_trial_verifies_the_saved_projection_and_rejects_changed_span(tmp_path):
    """Synthetic projection fixture only; no provider, server, or private study is reproduced."""
    from hashlib import sha256
    from services.evaluation.kernel import opaque
    from services.evaluation.pilot import corpus, design, LETTERS
    from services.evaluation.phoenix import spans, iso
    from services.evaluation.study import proof, export, manifest, diagnostics
    from services.evaluation.trial import Pair, NOTICE
    from services.evaluation.suite import save

    def digest(*parts):
        return sha256(repr(("synthetic-public-fixture", *parts)).encode()).hexdigest()

    def calls(key, operations):
        return [dict(ref=digest(key, op), op=op + ".0", input_tokens=100, output_tokens=25,
                     cash_micros=0, start_us=n * 100, end_us=n * 100 + 50)
                for n, op in enumerate(sorted(operations))]

    spec = design()
    pairs, ids = [], {}
    for index, case in enumerate(corpus().cases):
        task = spec["tasks"][case.id]
        for repeat in (1, 2):
            prefix = f"{case.id}.{repeat}"
            arms, grades = {}, {}
            for seat, arm in enumerate("ABC"):
                codes = list(LETTERS[seat * 4:(seat + 1) * 4])
                held = arm == "C" and task["trigger"] != "SKIP"
                ops = {"assess0", "assess1", "assess2", "assess3", "deliver"}
                if arm == "A":
                    ops.update(("open", "critique", "free"))
                else:
                    ops.update(("explore0", "explore1"))
                    ops.update(("first2", "first3", "debate0", "debate1") if held else ("explore2", "explore3"))
                arms[arm] = dict(project=opaque("synthetic", prefix, arm), panel="HELD" if held else "SKIPPED",
                                 participants=2 if held else 0, codes=codes,
                                 statuses=["REJECTED"] * 4, choice="base", packets=["abcde", "abcde"],
                                 first_pass=1, elapsed_us=10000, calls=calls(prefix + arm, ops))
                for code in codes:
                    grades[code] = dict(key=opaque("synthetic-grade", code), scores=[0] * 6,
                                        severe=False, grounded=False, baseline=True,
                                        status="UNMEASURED", saving=None)
            graph = {a: {b: False for b in LETTERS[i + 1:]} for i, a in enumerate(LETTERS)}
            pairs.append(Pair(case=case.id, repeat=repeat, order=spec["rotation"][(index+repeat-1)%3],
                              input_hash=digest(case.id, "input"), base=digest(case.id, "baseline"),
                              common=calls(case.id, {"baseline"}),
                              judging=calls(prefix + "judge", {"grade0", "grade4", "grade8", "pairs"}),
                              grades=grades, graph=graph, arms=arms))
            ids[prefix] = {code: opaque("synthetic-control", code) for code in LETTERS}

    arms, _ = export(tmp_path, pairs, manifest("0" * 40, "1" * 64))
    save(tmp_path / "controls.json", {"ids": ids, "report": diagnostics(pairs, ids), "notice": NOTICE})
    # Mock packet with real readback schema; stays only in pytest's temporary directory.
    health = {"version": "23.0.0", "health": "ok", "listeners": [["127.0.0.1", 16006]]}
    packet = {"disconnected": "verified", "replay": "identical", "health": health, "restarted": health,
              "experiments": [{"arm": arm.arm, "key": arm.key, "runs": [
                  {"case": row.case, "repeat": row.repeat, "trace": row.trace_id, "scores": row.scores,
                   "spans": [{"span": step["id"], "parent": step["parent"] or None, "name": step["name"],
                              "start": iso(step["start"]), "end": iso(step["end"]),
                              "counts": {k.split(".")[-1]: v for k, v in step["attributes"].items()
                                         if k.startswith("llm.token_count.")}}
                             for step in spans(arm, row)]}
                  for row in arm.rows]} for arm in arms]}
    path = tmp_path / "phoenix-proof.json"
    save(path, packet)
    result = proof(tmp_path)
    assert result["runs"] == 54 and result["spans"] == 542 and result["scores"] == 864
    data = json.loads(path.read_bytes())
    data["experiments"][1]["runs"][0]["spans"][1]["counts"]["prompt"] += 1
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="span"):
        proof(tmp_path)
