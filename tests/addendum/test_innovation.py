import pytest

from services.evaluation.innovation import Grade, portfolio, differences, tally


def rating(mechanism, **changes):
    return Grade.model_validate({"key": mechanism, "scores": [4] * 6, "baseline": False, "severe": False,
                                 "grounded": True, "status": "UNMEASURED", "saving": None, **changes})


def pairs(cards, *conflicts):
    return {a: {b: (a + b not in conflicts and b + a not in conflicts) for b in cards if a < b}
            for a in cards}


def test_summary_dependency_revision_and_checker():
    cards = {"a": rating("short", baseline=True, saving=2, status="PASSED"),
             "b": rating("dependency", status="FAILED"),
             "c": rating("dependency", status="FAILED"),
             "d": rating("validator", status="PASSED", saving=5)}
    graph = pairs(cards, "bc")
    scored = portfolio(cards, graph)
    assert scored["new"] == ["b", "d"] and scored["validated"] == ["d"]
    assert scored["improvements"] == {"a": 2}
    assert portfolio({"a": cards["a"]}, {"a": {}})["new"] == []
    assert portfolio({}, {})["validated"] == []
    with pytest.raises(ValueError):
        portfolio(cards, pairs({"a": 1}))


def test_non_transitive_graph_excludes_lower_grades_unknown_and_counterexamples():
    cards = {k: rating(k) for k in "abc"}
    result = portfolio(cards, pairs(cards, "ac"))
    assert len(result["new"]) == 2 and result["validated"] == []
    assert portfolio(cards, pairs(cards, "ab", "ac"))["new"] == ["b", "c"]
    cards.update(d=rating("d", grounded=False), e=rating("e", severe=True),
                 f=rating("f", scores=[5, 5, 2, 5, 5, 5]), g=rating("g", baseline=True))
    assert len(portfolio(cards, pairs(cards))["new"]) == 3
    with pytest.raises(ValueError):
        rating("d", scores=[4, 4, 4])
    with pytest.raises(ValueError):
        rating("d", status="PASSED")
    with pytest.raises(ValueError):
        portfolio(cards, {**pairs(cards), "a": {}})


def test_true_subset_is_maximized_separately_and_delta_signed():
    cards = {k: rating(k) for k in "abcd"}
    cards["c"] = rating("c", status="PASSED", saving=1)
    graph = pairs(cards, "bc", "ac")
    a = portfolio(cards, graph)
    b = portfolio({k: cards[k] for k in "ab"}, pairs({k: 1 for k in "ab"}))
    c = portfolio({"c": cards["c"]}, {"c": {}})
    assert a["new"] == ["a", "b", "d"] and a["validated"] == ["c"]
    delta = differences({"A": a, "B": b, "C": c}, cards, graph)
    assert delta == {"B-A": -1, "C-B": -1, "C_unique": [], "C_lost": []}
    assert differences({"A": a, "B": b, "C": c}, cards, pairs(cards))["C_lost"] == ["a", "b"]


def test_zero_denominator_cost_and_all_subjects_included():
    common = dict(requests=1, input_tokens=90, output_tokens=30, cash_micros=0, elapsed_ms=300)
    rows = [dict(new=2, validated=0, requests=2, input_tokens=8, output_tokens=4,
                 cash_micros=0, elapsed_ms=40, first_pass=1, final_pass=1, rework=0),
            dict(new=0, validated=0, requests=3, input_tokens=10, output_tokens=6,
                 cash_micros=0, elapsed_ms=60, first_pass=0, final_pass=1, rework=1)]
    result = tally(rows, common)
    assert result["rate_two"] == 0.5 and result["per_validated"] is None
    assert result["allocated"]["input_tokens"] == 48 and result["allocated"]["elapsed_ms"] == 200
    assert result["human_minutes"] is None and result["first_pass"] == 1
    rows[0]["validated"] = 2
    assert tally(rows, common)["per_validated"]["input_tokens"] == 24
    with pytest.raises(ValueError):
        tally([], common)


def test_post_hoc_identical_card_disagreement_is_visible_without_regrading():
    from services.evaluation.innovation import consistency
    cards = {"a": rating("baseline", baseline=True), "b": rating("same"),
             "c": rating("same", grounded=False)}
    graph = pairs(cards)
    controls = consistency(cards, graph, {"a": "original", "b": "same", "c": "same"},
                           {"A": ["a"], "B": ["b"], "C": ["c"]})
    assert controls["identical"] == controls["flagged_different"] == controls["eligibility_disagreement"] == 1
    assert controls["observed"] == {"A": 0, "B": 1, "C": 0}
    assert controls["unanimous"] == {"A": 0, "B": 0, "C": 0}
    assert controls["any_pass"] == {"A": 0, "B": 1, "C": 1}
    assert not cards["c"].grounded and graph["b"]["c"]
    with pytest.raises(ValueError):
        consistency(cards, graph, {"a": "one"}, {"A": ["a"], "B": ["b"], "C": ["c"]})
