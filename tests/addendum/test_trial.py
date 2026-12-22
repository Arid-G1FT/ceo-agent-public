"""Synthetic protocol tests. No model process or network."""
import json

import pytest

from services.evaluation import pilot
from services.evaluation.llama import Journal


class Fixture:
    def __init__(self):
        self.work = []
        self.counter = 0

    def __call__(self, body):
        self.work.append(body)
        self.counter += 1

        def fill(s, name=""):
            if "enum" in s:
                return s["enum"][0]
            if "pattern" in s:
                return "abcde"
            if s["type"] == "object":
                return {k: fill(v, k) for k, v in s["properties"].items()}
            if s["type"] == "boolean":
                return name in ("grounded", "different")
            return f"短句{self.counter}"

        content = fill(body["response_format"]["json_schema"]["schema"])
        return {"id": "mock-" + str(self.counter), "choices": [{"finish_reason": "stop",
                "message": {"content": json.dumps(content, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 77, "completion_tokens": 25, "total_tokens": 102}}


@pytest.fixture
def trial(tmp_path, monkeypatch, lab):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    study = pilot.design()
    book = Journal(tmp_path / "study.sqlite", study["limits"],
                   history={"requests": 0, "tokens": 0, "cash_micros": 0, "reserved": 0})
    return lab.client, book, Fixture()


def test_registration_and_frozen_quality_checks():
    spec = pilot.design()
    assert spec["repeats"] == 2 and spec["rotation"] == ["ABC", "BCA", "CAB"]
    assert {r["trigger"] for r in spec["tasks"].values()} >= {"CONFLICT", "SKIP", "GAP"}
    assert set(spec["tasks"]) == {case.id for case in pilot.corpus().cases}
    task = spec["tasks"]["retry"]
    assert pilot.check(task, "ab", "ab") == (False, None)
    assert pilot.check(task, *task["required"])[0]
    assert not pilot.check(task, "abcdef", "abcdef")[0]
    assert not pilot.check(task, "aabb", "ab")[0]


@pytest.mark.parametrize(("name", "held"), [("retry", True), ("no_new", False)])
def test_real_kernel_path_isolated_blind_judging_and_journal_replay(trial, name, held):
    client, book, fake = trial
    case = next(c for c in pilot.corpus().cases if c.id == name)
    result = pilot.run_pair(client, book, fake, case, 1)
    assert set(result["arms"]) == {"A", "B", "C"}
    assert result["arms"]["C"]["panel"]["outcome"] == ("HELD" if held else "SKIPPED")
    assert result["arms"]["C"]["panel"]["participants"] == (2 if held else 0)
    for arm in result["arms"].values():
        assert len(arm["cards"]) == 4 and arm["settled"] and not arm["activated"]
    messages = [w["messages"][0]["content"] for w in fake.work]
    first = [p for p in messages if "封存首稿" in p]
    assert len(first) == (2 if held else 0)
    assert all("基准正文" not in p and "匿名选项" not in p for p in first)
    judges = [p for p in messages if "匿名评委" in p]
    assert judges and all(all(k not in p for k in ("strategy", "author", "FIRST", "DEBATE", "actor"))
                          for p in judges)
    assert book.totals()["requests"] == len(fake.work)
    resumed = pilot.run_pair(client, book, lambda body: pytest.fail("extra inference"), case, 1)
    assert resumed["grades"] == result["grades"] and resumed["graph"] == result["graph"]
    assert book.totals()["reserved"] == 0
    if not held:
        assert all(g["baseline"] for g in result["grades"].values())


def test_unscored_or_incomplete_eval_cannot_pass(trial):
    client, book, fake = trial
    def bad(body):
        result = fake(body)
        result["choices"][0]["message"]["content"] = "{}"
        return result
    with pytest.raises(ValueError):
        pilot.run_pair(client, book, bad, pilot.corpus().cases[0], 1)
    assert book.totals()["tokens"] and not book.totals()["reserved"]


def test_calibration_requires_causal_directions_and_rejects_bare_field_copies(trial):
    _, book, fake = trial
    task = pilot.design()["tasks"]["retry"]
    session = pilot.Session(book, fake, "probe", 1, task, "减少输入")
    base = {"key": "统一摘要", "summary": "交付全部合规字段"}
    pilot._free(session, base)
    assert "因果机制" in fake.work[0]["messages"][0]["content"]
    assert "mechanism" in fake.work[-1]["messages"][0]["content"]
    assert "罗列字段" in pilot.SCALE
    masked = {k: {"mechanism": "商品编号"} for k in pilot.LETTERS}
    grades, _ = pilot._judge(session, base, masked)
    assert all(not grade["grounded"] for grade in grades.values())


def test_resume_refuses_different_protocol_or_outstanding_or_unaccounted_calls(trial, tmp_path):
    from services.evaluation.trial import collect, verify_journal
    client, book, fake = trial
    out = tmp_path / "results"
    out.mkdir()
    case = pilot.corpus().cases[0]
    data = collect(client, out, book, fake, case, 1)
    verify_journal(book, [data])
    assert collect(client, out, book, None, case, 1) == data
    with pytest.raises(ValueError):
        collect(client, out, book, None, case, 2)
    assert book.totals()["reserved"] == 0
    data["arms"]["B"]["calls"][0]["input_tokens"] += 1
    with pytest.raises(ValueError):
        verify_journal(book, [data])


def test_incomplete_pair_blind_scores_and_unscoped_claims_block_publication(trial):
    from services.evaluation.trial import anonymize, summarize
    client, book, fake = trial
    case = pilot.corpus().cases[0]
    raw = pilot.run_pair(client, book, fake, case, 1)
    sample = anonymize(raw)
    assert "短句" not in sample.model_dump_json()
    with pytest.raises(ValueError):
        summarize([sample])
    raw["arms"]["B"]["activated"] = True
    with pytest.raises(ValueError):
        anonymize(raw)
    raw["arms"]["B"]["activated"] = False
    del raw["grades"]["a"]
    with pytest.raises(ValueError):
        anonymize(raw)


def test_results_redacted_recomputed_and_no_paid_mode(tmp_path):
    from services.evaluation.study import opening, manifest, replay, export, read
    assert opening(109, 105721)["cash_micros"] == 0
    with pytest.raises(ValueError):
        opening(-1, 2)
    info = manifest("a" * 40, "1" * 64)
    assert info["model"] == "qwen3-4b-instruct-2507-q5_k_m" and info["protocol"]
    with pytest.raises(ValueError):
        export(tmp_path, [], info)
    with pytest.raises((ValueError, FileNotFoundError)):
        read(tmp_path)
    with pytest.raises(ValueError):
        replay({"arms": {}, "grades": 1}, {"arms": {}, "grades": 0})


def test_control_report_recomputes_only_from_masked_rows(trial):
    from services.evaluation.study import identifiers, diagnostics
    from services.evaluation.trial import anonymize
    client, book, fake = trial
    case = pilot.corpus().cases[0]
    raw = pilot.run_pair(client, book, fake, case, 1)
    ids = identifiers([raw])
    assert "短句" not in str(ids) and len(ids["direct.1"]) == 12
    pairs = [anonymize(raw)]
    report = diagnostics(pairs, ids)
    assert report["identical"] > 0 and report["observed"]["A"] == 1
    assert report["subgroups"]["SKIPPED"]["n"] == 1
    ids["direct.1"]["a"] = "unmasked!"
    with pytest.raises(ValueError):
        diagnostics(pairs, ids)
