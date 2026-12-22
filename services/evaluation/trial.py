"""Audit an immutable local model trial. Only the closed, de-identified projection may be exported."""
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from services.control_plane.host_common import fingerprint
from services.control_plane.planning.explore import DIMENSIONS, canonical
from services.evaluation.innovation import COST, Grade, differences, portfolio, tally
from services.evaluation.kernel import Anon, Closed, Count, opaque
from services.evaluation.llama import MODEL, _receipt
from services.evaluation.pilot import LETTERS, check, corpus, design, run_pair
from services.evaluation.suite import CaseID, Context, Digest, group_planning, save

NOTICE = "合成题本地模型试点，未经人工抽验，不代表业务收益。"
Strategy = Literal["A", "B", "C"]
Code = Annotated[str, Field(pattern=r"^[a-l]$")]
Op = Annotated[str, Field(pattern=r"^(baseline|open|critique|free|explore[0-3]|assess[0-3]|first[23]|debate[01]|grade[048]|pairs|deliver|rework)\.[01]$")]


def require(ok, error):
    if not ok:
        raise ValueError(error)


def collect(client, out, book, send, case, repeat):
    path = out / f"{case.id}.{repeat}.json"
    if path.exists():
        payload = json.loads(path.read_bytes())
        require(fingerprint(payload["result"]) == payload["stamp"], "altered source result")
        return payload["result"]
    require(send is not None, "missing trial")
    raw = run_pair(client, book, send, case, repeat)
    temporary = path.with_suffix(".partial")
    save(temporary, {"stamp": fingerprint(raw), "result": raw})
    temporary.rename(path)
    return raw


def verify_journal(book, pairs):
    expected = {}
    common = {}
    for pair in pairs:
        key = pair["case"]
        require(common.setdefault(key, pair["common"]) == pair["common"], "different baseline charges")
        prefix = f"{key}.{pair['repeat']}."
        contents = {k: r["calls"] for k, r in pair["arms"].items()}
        contents["J"] = pair["judging"]
        for k, calls in contents.items():
            for call in calls:
                require((prefix + k, call["op"]) not in expected, "duplicate receipt")
                expected[prefix + k, call["op"]] = call
    for key, calls in common.items():
        for call in calls:
            expected[key + ".base", call["op"]] = call
    with closing(sqlite3.connect(f"file:{Path(book.path).as_posix()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute("SELECT * FROM calls"):
            k = (row["bucket"], row["op"])
            require(not row["reserved"] and row["stamp"] == fingerprint([*k, json.loads(row["request"])]),
                    "unsettled or inconsistent receipt")
            receipt = _receipt(row)
            require(expected.pop(k, None) == {"op": k[1], **receipt.usage, "start_us": receipt.start_us,
                                             "end_us": receipt.end_us}, "journal mismatch")
    require(not expected, "missing journal entries")


class Call(Closed):
    ref: Digest
    op: Op
    input_tokens: Count
    output_tokens: Count
    cash_micros: Literal[0]
    start_us: Count
    end_us: Count


class Entry(Closed):
    project: Anon
    panel: Literal["SKIPPED", "HELD", "DEGRADED"]
    participants: Count
    codes: list[Code] = Field(min_length=4, max_length=4)
    statuses: list[Literal["SELECTED", "DUPLICATE", "REJECTED", "RESERVE"]] = Field(min_length=4, max_length=4)
    choice: Annotated[str, Field(pattern="^([a-l]|base)$")]
    packets: list[Annotated[str, Field(pattern="^[a-f]{1,6}$")]] = Field(min_length=2, max_length=2)
    first_pass: Literal[0, 1]
    elapsed_us: Count
    calls: list[Call] = Field(min_length=1)


class Pair(Closed):
    case: CaseID
    repeat: Literal[1, 2]
    order: Literal["ABC", "BCA", "CAB"]
    input_hash: Digest
    base: Digest
    common: list[Call] = Field(min_length=1)
    judging: list[Call] = Field(min_length=1)
    grades: dict[Code, Grade]
    graph: dict[Code, dict[Code, bool]]
    arms: dict[Strategy, Entry]


def anonymize(raw):
    task = design()["tasks"][raw["case"]]
    require(set(raw["grades"]) == set(LETTERS) and set(raw["arms"]) == set("ABC"), "incomplete trial")
    grades, arms = {}, {}
    for k, row in raw["arms"].items():
        require(row["settled"] and not row["activated"], "side effect or missing settlement")
        output = row["delivery"]
        passed, saved = check(task, *output["packets"])
        require(output["final_pass"] == int(passed) and saved == output["saving"]
                and output["rework"] == 1 - output["first_pass"], "delivery mismatch")
        arms[k] = Entry(**{a: row[a] for a in ("project", "codes", "statuses", "calls", "elapsed_us")},
                        **{a: output[a] for a in ("choice", "packets", "first_pass")},
                        panel=row["panel"]["outcome"], participants=row["panel"]["participants"])
        for code, card in zip(row["codes"], row["cards"], strict=True):
            grade = raw["grades"][code]
            selected = code == output["choice"]
            status = "UNMEASURED" if not selected else "PASSED" if passed and saved > 0 else "FAILED"
            key = canonical(card["key"])
            grades[code] = Grade(key=opaque(key), scores=[grade[d] for d in DIMENSIONS],
                                 severe=grade["severe"], grounded=grade["grounded"],
                                 baseline=grade["baseline"] or key == canonical(raw["baseline_key"]),
                                 status=status, saving=saved if status == "PASSED" else None)
    return Pair(**{a: raw[a] for a in ("case", "repeat", "order", "input_hash", "base", "common", "judging", "graph")},
                arms=arms, grades=grades)


def cost(calls, elapsed=None):
    total = sum(c.end_us - c.start_us for c in calls)
    require(all(c.start_us <= c.end_us and c.input_tokens + c.output_tokens > 0 for c in calls), "invalid usage")
    require(elapsed is None or elapsed >= total, "elapsed time mismatch")
    return dict(requests=len(calls), input_tokens=sum(c.input_tokens for c in calls),
                output_tokens=sum(c.output_tokens for c in calls), cash_micros=0,
                elapsed_ms=round((total if elapsed is None else elapsed) / 1000, 3))


def _ops(calls, expected):
    actual = [c.op for c in calls]
    require(len(actual) == len(set(actual)) and {c[:-2] for c in actual} == expected
            and all(k + ".0" in actual for k in expected), "missing or repeated model step")


def _validate(pair, task, index):
    require(set(pair.arms) == set("ABC") and set(pair.grades) == set(LETTERS)
            and sorted(i for row in pair.arms.values() for i in row.codes) == list(LETTERS)
            and pair.order == design()["rotation"][(index + pair.repeat - 1) % 3], "sample pairing")
    require(set(pair.graph) == set(LETTERS) and all(
        set(pair.graph[a]) == set(LETTERS[i+1:]) for i, a in enumerate(LETTERS)), "pairwise comparison coverage")
    _ops(pair.common, {"baseline"})
    _ops(pair.judging, {"grade0", "grade4", "grade8", "pairs"})
    for k, r in pair.arms.items():
        held = k == "C" and task["trigger"] != "SKIP"
        require((r.panel, r.participants) == (("HELD", 2) if held else ("SKIPPED", 0)), "trigger mismatch")
        expected = {"assess0", "assess1", "assess2", "assess3", "deliver"}
        if not r.first_pass:
            expected.add("rework")
        if k == "A":
            expected.update(("open", "critique", "free"))
        else:
            expected.update(("explore0", "explore1"))
            expected.update(("first2", "first3", "debate0", "debate1") if held else ("explore2", "explore3"))
        _ops(r.calls, expected)
        passed, saving = check(task, *r.packets)
        eligible = []
        for code, status in zip(r.codes, r.statuses, strict=True):
            g = pair.grades[code]
            require(len(g.key) == 32 and all(c in "0123456789abcdef" for c in g.key), "unmasked direction")
            if status == "SELECTED" and g.grounded and not g.severe and min(g.scores[2:]) >= 3:
                eligible.append(code)
            tested = code == r.choice
            result = "UNMEASURED" if not tested else "PASSED" if passed and saving > 0 else "FAILED"
            require(g.status == result and (result != "PASSED" or g.saving == saving), "wrong experiment status")
        require(r.choice in (eligible or ["base"]) and (not r.first_pass or passed), "invalid delivery")


class Trace(Closed):
    project: Anon
    start_us: Count
    end_us: Count
    calls: list[Call]


class Row(Closed):
    case: CaseID
    repeat: Count
    input_hash: Digest
    trace_id: Anon
    sample: Trace
    context: Context
    scores: dict[str, int | float | None]
    error: None = None


class Experiment(Closed):
    arm: Strategy
    dataset_hash: Digest
    protocol: Digest
    commit: Annotated[str, Field(pattern="^[0-9a-f]{40}$")]
    source_hash: Digest
    model: Literal["qwen3-4b-instruct-2507-q5_k_m"] = MODEL
    rubric: Literal["innovation-v1"] = "innovation-v1"
    repeats: Literal[2] = 2
    rows: list[Row]
    notice: str = NOTICE

    @property
    def key(self):
        return opaque(self.model_dump())


def _stats(rows, common):
    arms = {k: tally([row.scores for row in group], common) for k, group in rows.items()}
    deltas = {}
    gates = design()["adoption"]
    for high, low in ("BA", "CB"):
        b, a = arms[high], arms[low]
        x, y = b["allocated"], a["allocated"]
        change = (b["new"] - a["new"]) / b["n"]
        token_ratio = (x["input_tokens"] + x["output_tokens"]) / (y["input_tokens"] + y["output_tokens"])
        time_ratio = x["elapsed_ms"] / y["elapsed_ms"] if y["elapsed_ms"] else None
        qualified = (change >= gates["min_directions_gain"] and b["validated"] >= a["validated"]
                     and b["first_pass"] >= a["first_pass"] and b["final_pass"] >= a["final_pass"]
                     and token_ratio <= gates["max_token_ratio"]
                     and time_ratio is not None and time_ratio <= gates["max_elapsed_ratio"])
        deltas[f"{high}-{low}"] = {"mean": change, "token_ratio": token_ratio,
                                   "elapsed_ratio": time_ratio, "meets_effect_and_cost": qualified}
    return {"arms": arms, "deltas": deltas, "common": common}


def summarize(pairs):
    spec = design()
    suite = corpus()
    cases = {r.id: r for r in suite.cases}
    expected = {(k, n) for k in cases for n in range(1, spec["repeats"] + 1)}
    require(len(pairs) == len(expected) and {(p.case, p.repeat) for p in pairs} == expected, "incomplete study")
    limits = spec["total_limits_per_arm_including_shared"]
    common, seen, projects = {}, set(), set()
    rows, details = {k: [] for k in "ABC"}, []
    for p in pairs:
        task = spec["tasks"][p.case]
        _validate(p, task, list(cases).index(p.case))
        base = (p.common, p.base, p.input_hash)
        require(common.setdefault(p.case, base) == base, "reference changed across repetitions")
        arms = {}
        for k, r in p.arms.items():
            require(r.project not in projects, "shared project")
            projects.add(r.project)
            direct = cost(r.calls, r.elapsed_us)
            shared = cost(p.judging)
            baseline = cost(p.common)
            allocated = {t: direct[t] + (shared[t] + baseline[t] / spec["repeats"]) / 3 for t in COST}
            require(allocated["requests"] <= limits["requests"] and allocated["elapsed_ms"] <= limits["elapsed_ms"]
                    and allocated["input_tokens"] + allocated["output_tokens"] <= limits["tokens"], "resource limit")
            result = portfolio({c: p.grades[c] for c in r.codes}, p.graph)
            arms[k] = result
            passed, saving = check(task, *r.packets)
            scores = dict(**direct, new=len(result["new"]), validated=len(result["validated"]),
                          improvements=len(result["improvements"]), saving=saving, first_pass=r.first_pass,
                          final_pass=int(passed), rework=1-r.first_pass, participants=r.participants,
                          attempted=int(r.panel != "SKIPPED"), unknown=sum(
                              p.grades[c].status == "UNMEASURED" for c in r.codes), human_minutes=None)
            ctx = Context(strategy=k, common_baseline=p.base, reason=task["trigger"] if k == "C" else "NOT_REQUESTED",
                          directions=[opaque(p.case, p.repeat, c) for c in result["new"]],
                          score_version="innovation-v1", cost_owner="PLANNING", evidence="VERIFIED")
            trace = Trace(project=r.project, start_us=r.calls[0].start_us, end_us=r.calls[-1].end_us, calls=r.calls)
            rows[k].append(Row(case=p.case, repeat=p.repeat, input_hash=p.input_hash, context=ctx, scores=scores,
                               trace_id=opaque(p.case, p.repeat, k, r.project), sample=trace))
        details.append({"case": p.case, "repeat": p.repeat, "split": cases[p.case].split,
                        "arms": arms, **differences(arms, p.grades, p.graph)})
    group_planning(rows)
    all_calls = [c for base, _, _ in common.values() for c in base] + [c for p in pairs for c in p.judging]
    shared = cost(all_calls)
    direct = [c for group in rows.values() for row in group for c in row.sample.calls]
    for call in all_calls + direct:
        require(call.ref not in seen, "duplicate call")
        seen.add(call.ref)
    report = _stats(rows, shared)
    heldout = {c.id for c in suite.cases if c.split == "holdout"}
    hold_cost = cost([c for key in heldout for c in common[key][0]] +
                     [c for p in pairs if p.case in heldout for c in p.judging])
    panel = [pair.arms["C"] for pair in pairs]
    report.update(pairs=details, usage=cost(direct + all_calls), baseline=cost(
        [c for base, _, _ in common.values() for c in base]), judge=cost([c for p in pairs for c in p.judging]),
        distribution={k: dict(Counter(str(d[k]) for d in details)) for k in ("B-A", "C-B")},
        trigger={"triggered": sum(r.panel != "SKIPPED" for r in panel),
                 "held": sum(r.panel == "HELD" and r.participants > 0 for r in panel),
                 "degraded": sum(r.panel == "DEGRADED" for r in panel), "failed": 0,
                 "skipped": sum(r.panel == "SKIPPED" for r in panel)},
        holdout=_stats({k: [row for row in group if row.case in heldout] for k, group in rows.items()}, hold_cost),
        default_enabled=False, eligible_for_rollout=False, independent_cases=len(cases),
        limitation="独立题数低于各族预登记下限，模拟字段包只验证保留约束和字段节省。", notice=NOTICE)
    return rows, report
