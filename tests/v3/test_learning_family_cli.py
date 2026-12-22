"""CLI acceptance using public data. No model, release, production store or secret holdout."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from services.control_plane import learning_bridge as bridge
from services.control_plane import learning_families as bounded
from services.control_plane.learning import digest

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples/learning/public-work-triage-v1.json"
FAMILY = ROOT / "services/control_plane/learning_fixtures/work-triage-v1.json"


def fixtures():
    return bounded.read_json_file(FAMILY), bounded.read_json_file(EXAMPLE)


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


def test_actual_cli_round_tie_and_better_worse_are_read_only(tmp_path):
    _, cand = fixtures()
    decision = {"when": {"kind": "release", "urgency": "routine"}, "then": "review"}
    for name, rules, expected, n in [
        ("tie", cand["program"]["rules"], "NOT_PROMOTED", 3),
        ("positive", [decision, *cand["program"]["rules"]], "IMPROVED_ON_DECLARED_FIXTURE", 4),
        ("negative", [], "NOT_PROMOTED", 1),
    ]:
        prop = {**cand, "program": {"rules": rules, "otherwise": "queue"}}
        path = write(tmp_path / "proposal.json", prop)
        db = tmp_path / "not-created.sqlite3"
        args = [sys.executable, "-m", "services.control_plane.learning_bridge", "score", str(path)]
        run = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=20,
                             env={**os.environ, "CEO_AGENT_DB": str(db)})
        assert run.returncode == 0, run.stderr
        out = json.loads(run.stdout)
        assert out["status"] == expected and out["holdout"] == {"before": 3, "after": n, "total": 4}
        assert out["distinct_holdout_repairs"] == int(name == "positive")
        assert out["publication"] == "NOT_SUPPORTED_BY_OFFLINE_EVALUATOR" and out["adoption"] == "NOT_OBSERVED"
        assert out["production_effect"] == "UNKNOWN" and out["custodian_blind_holdout"] == "NOT_VERIFIED"
        assert not db.exists()
        assert bridge.main(["promote", "no-project", str(path), "review-a", "review-b"]) == 2


def test_new_domain_without_new_python_registration_or_network(tmp_path, capsys):
    # Independently prepared public toy; original builtin entry is not used here.
    baseline = {"rules": [], "otherwise": "hold"}
    data = {"format": "kernel-eval-family/v1", "id": "document-routing/v1",
            "adapter": "ordered-enum-rules/v1", "features": {"section": ["intro", "appendix", "index"]},
            "labels": ["hold", "pass"], "group_by": ["section"], "baseline": baseline,
            "development": [{"id": "opening", "inputs": {"section": "intro"}, "expected": "hold"}],
            "holdout": [{"id": "end", "inputs": {"section": "appendix"}, "expected": "pass"},
                        {"id": "lookup", "inputs": {"section": "index"}, "expected": "hold"}]}
    h = digest(data)
    proposal = {"format": bounded.FORMAT, "family": data["id"], "family_sha256": h, "development_cases": ["opening"],
                "program": {"rules": [{"when": {"section": "appendix"}, "then": "pass"}], "otherwise": "hold"}}
    p, f = write(tmp_path / "candidate.json", proposal), write(tmp_path / "frozen.json", data)
    assert bridge.main(["score", str(p), "--family-file", str(f), "--family-sha256", h]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["holdout"] == {"before": 1, "after": 2, "total": 2}
    assert report["status"] == "IMPROVED_ON_DECLARED_FIXTURE"
    assert bridge.main(["score", str(p)]) == 2  # unseen family without its pin
    assert bridge.main(["score", str(p), "--family-file", str(f)]) == 2
    assert bridge.main(["score", str(p), "--family-file", str(f), "--family-sha256", "0"*64]) == 2
    # A real unseen field outcome remains unknown, not borrowed from fixture performance.


def test_changed_row_but_same_development_repair_not_strict_unseen_gain(tmp_path):
    f, p = fixtures()
    f["id"] = p["family"] = "derivative/v1"
    p["program"]["rules"].insert(0, {"when": {"urgency": "routine"}, "then": "review"})
    f["development"][0]["expected"] = "review"
    f["holdout"][0]["expected"] = "review"
    h = p["family_sha256"] = digest(f)
    out = bounded.score_family(p, write(tmp_path / "family", f), h)
    assert out["holdout"]["after"] > out["holdout"]["before"]
    assert out["distinct_holdout_repairs"] == 0 and out["status"] == "NOT_PROMOTED"


@pytest.mark.parametrize("bad", ["adapter", "case-id", "copy", "group", "undeclared-feature", "unknown-label",
                                 "operator", "code", "split", "digest", "version", "baseline", "builtin-shadow",
                                 "unbounded", "wrong-scope"])
def test_cannot_inject_scoring_or_replace_frozen_definition(tmp_path, bad):
    f, p = fixtures()
    f["id"] = p["family"] = "custom-synthetic/v1"
    if bad == "adapter":
        f["adapter"] = "python.module:eval"
    elif bad == "case-id":
        f["holdout"][0]["id"] = f["development"][0]["id"]
    elif bad == "copy":
        f["holdout"][0]["inputs"] = f["development"][0]["inputs"]
    elif bad == "group":
        f["holdout"][0]["inputs"] = {"kind": "question", "urgency": "urgent"}
    elif bad == "undeclared-feature":
        p["program"]["rules"][0]["when"] = {"unknown": "urgent"}
    elif bad == "unknown-label":
        p["program"]["otherwise"] = "unregistered"
    elif bad == "operator":
        p["program"]["rules"][0]["predicate"] = "evaluate"
    elif bad == "code":
        p["program"]["rules"][0]["when"] = {"kind": {"expr": "unsupported"}}
    elif bad == "split":
        p["development_cases"] = [f["holdout"][0]["id"]]
    elif bad == "version":
        f["format"] = "v0"
    elif bad == "baseline":
        p["baseline"] = f["baseline"]
    elif bad == "builtin-shadow":
        f["id"] = p["family"] = "work-triage/v1"
        f["baseline"] = {"rules": [], "otherwise": "review"}
    elif bad == "unbounded":
        p["program"]["rules"] *= 33
    elif bad == "wrong-scope":
        p["family"] = "other/v1"
    h = digest(f)
    p["family_sha256"] = "0"*64 if bad == "digest" else h
    with pytest.raises(ValueError):
        bounded.score_family(p, write(tmp_path / "frozen.json", f), h)


def test_missing_holdout_is_unmeasured_and_duplicate_json_fails(tmp_path):
    family, candidate = fixtures()
    family["id"] = candidate["family"] = "no-test/v1"
    family["holdout"] = []
    pin = candidate["family_sha256"] = digest(family)
    out = bounded.score_family(candidate, write(tmp_path / "test", family), pin)
    assert out["status"] == "INSUFFICIENT_INDEPENDENT_CASES" and out["holdout"]["total"] == 0
    bad = tmp_path / "ambiguous.json"
    bad.write_text('{"format":"first","format":"second"}')
    assert bridge.main(["score", str(bad)]) == 2


def test_cleaning_entry_stays_default_off_and_unchanged(tmp_path, monkeypatch, capsys):
    db = tmp_path / "unused"
    monkeypatch.setenv("CEO_AGENT_DB", str(db))
    assert bridge.main(["score", str(EXAMPLE.with_name("public-cleaning-v1.json"))]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "NOT_PROMOTED" and out["independent_before"] == out["independent_after"] == 3
    assert not db.exists()
