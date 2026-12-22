"""Recompute blinded, pairwise idea yield. A passed experiment is a separate outcome."""
from itertools import combinations
from typing import Annotated, Literal

from pydantic import Field, model_validator

from services.control_plane.planning.explore import canonical
from services.evaluation.kernel import Closed

COST = ("requests", "input_tokens", "output_tokens", "cash_micros", "elapsed_ms")


class Grade(Closed):
    key: str = Field(min_length=1, max_length=2000)
    scores: list[Annotated[int, Field(ge=0, le=5)]] = Field(min_length=6, max_length=6)
    baseline: bool
    severe: bool
    grounded: bool
    status: Literal["PASSED", "FAILED", "UNMEASURED"]
    saving: int | None

    @model_validator(mode="after")
    def evidence(self):
        if (self.status == "PASSED") != (self.saving is not None):
            raise ValueError("missing or inconsistent effect measurement")
        return self


def _different(a, b, cards, graph):
    if a == b:
        return False
    left, right = sorted((a, b))
    different = graph.get(left, {}).get(right)
    if type(different) is not bool:
        raise ValueError("missing pairwise assessment")
    return different and canonical(cards[left].key) != canonical(cards[right].key)


def _maximum(keys, edges):
    # Pairwise difference need not be transitive. A greedy pass can undercount.
    for size in range(len(keys), 0, -1):
        for group in combinations(sorted(keys), size):
            if all(pair in edges for pair in combinations(group, 2)):
                return list(group)
    return []


def portfolio(cards, graph):
    if len(cards) > 16:
        raise ValueError("candidate limit")
    edges = {(a, b) for a, b in combinations(sorted(cards), 2) if _different(a, b, cards, graph)}

    sound = {k: g for k, g in cards.items() if not g.severe and g.grounded and min(g.scores[2:]) >= 3}
    new = {k: g for k, g in sound.items() if not g.baseline and min(g.scores[:2]) >= 3}
    return {"new": _maximum(new, edges),
            "validated": _maximum([k for k, g in new.items() if g.status == "PASSED"], edges),
            "improvements": {k: g.saving for k, g in sound.items() if g.baseline and g.saving is not None}}


def consistency(cards, graph, ids, arms):
    """Exploratory bounds only. Do not change the locked grades or delivery decisions."""
    if set(cards) != set(ids) or sorted(cards) != sorted(c for codes in arms.values() for c in codes):
        raise ValueError("incomplete blind controls")
    passed = {k: bool(portfolio({k: g}, {})["new"]) for k, g in cards.items()}
    duplicates = [(a, b) for a, b in combinations(sorted(cards), 2) if ids[a] == ids[b]]
    edges = {(a, b) for a, b in combinations(sorted(cards), 2) if _different(a, b, cards, graph)}
    answers = {k: [passed[v] for v in cards if ids[v] == ids[k]] for k in cards}

    def counts(criteria):
        return {k: len(_maximum([c for c in codes if criteria[c]], edges)) for k, codes in arms.items()}

    return {"identical": len(duplicates), "flagged_different": sum(graph[a][b] for a, b in duplicates),
            "eligibility_disagreement": sum(passed[a] != passed[b] for a, b in duplicates),
            "observed": counts(passed), "unanimous": counts({k: all(v) for k, v in answers.items()}),
            "any_pass": counts({k: any(v) for k, v in answers.items()})}


def differences(arms, cards, graph):
    a, b, c = (arms[k]["new"] for k in "ABC")

    def exclusive(left, right):
        return [i for i in left if all(_different(i, j, cards, graph) for j in right)]

    return {"B-A": len(b) - len(a), "C-B": len(c) - len(b),
            "C_unique": exclusive(c, b), "C_lost": exclusive(b, c)}


def tally(rows, common):
    if not rows:
        raise ValueError("empty trial")
    stats = {k: sum(row[k] for row in rows) for k in ("new", "validated", "first_pass", "final_pass", "rework")}
    direct = {k: sum(row[k] for row in rows) for k in COST}
    allocated = {k: direct[k] + common[k] / 3 for k in COST}
    count = stats["validated"]
    return {**stats, "n": len(rows), "rate_two": sum(row["new"] >= 2 for row in rows) / len(rows),
            "direct": direct, "allocated": allocated, "human_minutes": None,
            "per_validated": {k: v / count for k, v in allocated.items()} if count else None}
