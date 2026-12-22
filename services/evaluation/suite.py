"""Pinned synthetic benchmark, reproducible without Phoenix or an LLM."""
import json
import os
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from services.control_plane.host_common import fingerprint
from services.evaluation.kernel import Anon, Closed, Count, Sample, metrics, opaque

ROOT = Path(__file__).resolve().parents[2]
NOTICE = "合成回放，未经人工抽验"
Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
CaseID = Literal["direct", "retry", "pending", "missing", "resume", "timeout", "cancel", "unauthorized", "no_new"]
Arm = Literal["baseline", "candidate", "A", "B", "C"]
Score = int | float | None


class Case(Closed):
    id: CaseID
    split: Literal["development", "regression", "holdout"]
    goal: str
    usage: list[list[Count]]


class Corpus(Closed):
    version: Literal["ceoa-synthetic-v1"]
    rubric: Literal["receipts-v1"]
    limits: dict[str, Count]
    cases: list[Case] = Field(min_length=1)


def corpus():
    result = Corpus.model_validate_json(Path(__file__).with_name("corpus.json").read_bytes())
    if len({c.id for c in result.cases}) != len(result.cases):
        raise ValueError("duplicate case")
    return result


class Context(Closed):
    strategy: Literal["ONE", "A", "B", "C"]
    common_baseline: Digest
    reason: Literal["NOT_REQUESTED", "SKIP", "GAP", "CONFLICT", "CONCENTRATED", "DEGRADED"]
    directions: list[Anon] = Field(default_factory=list)
    evidence: Literal["VERIFIED", "EXPECTED_FAILURE", "UNKNOWN"]
    score_version: Literal["receipts-v1", "innovation-v1"] = "receipts-v1"
    cost_owner: Literal["EXECUTION", "PLANNING"] = "EXECUTION"


class Row(Closed):
    case: CaseID
    repeat: Annotated[int, Field(ge=1)]
    trace_id: Anon
    input_hash: Digest
    sample: Sample
    context: Context
    scores: dict[str, Score]
    checks: list[Literal["same_attempt", "rejected_incomplete"]]
    error: Literal["EVALUATOR_FAILED"] | None = None


class Experiment(Closed):
    arm: Arm
    dataset_hash: Digest
    commit: Annotated[str, Field(pattern="^[0-9a-f]{40}$")]
    source_hash: Digest
    model: Literal["none"] = "none"
    reasoning: Literal["none"] = "none"
    tools: Literal["local-text"] = "local-text"
    rubric: Literal["receipts-v1"] = "receipts-v1"
    limits: dict[str, Count]
    repeats: Annotated[int, Field(ge=1, le=20)]
    rows: list[Row]
    notice: Literal["合成回放，未经人工抽验"] = NOTICE

    @property
    def key(self):
        return opaque(self.model_dump())


def run_arm(client, db, arm, repeats, lifecycle):
    data = corpus()
    dataset_hash = fingerprint(data.model_dump())
    rows = []
    for repeat in range(1, repeats + 1):
        for case in data.cases:
            sample, checks = lifecycle(client, db, case, data.limits)
            original = fingerprint(case.model_dump())
            context = Context(strategy="ONE", common_baseline=original, reason="NOT_REQUESTED",
                              evidence="EXPECTED_FAILURE" if case.id in ("timeout", "cancel") else "VERIFIED")
            rows.append(Row(case=case.id, repeat=repeat, sample=sample, checks=checks, input_hash=original,
                            trace_id=opaque(dataset_hash, arm, case.id, repeat, sample.project),
                            scores=metrics(sample), context=context))
    return Experiment(arm=arm, dataset_hash=dataset_hash, commit=os.environ["CEOA_EVAL_COMMIT"],
                      source_hash=os.environ["CEOA_EVAL_SOURCE"], limits=data.limits, repeats=repeats, rows=rows)


def source():
    code = sha256()
    for directory in ("packages", "services"):
        for path in sorted((ROOT / directory).rglob("*.py")):
            code.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
            code.update(path.read_bytes().replace(b"\r\n", b"\n"))
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    return revision, code.hexdigest()


def isolated(root, module, *args):
    revision, digest = source()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL")
               if k in os.environ}
        env.update(CEOA_EVAL_COMMIT=revision, CEOA_EVAL_SOURCE=digest, PYTHONUTF8="1",
                   HOME=tmp, USERPROFILE=tmp, TEMP=tmp, TMP=tmp, TMPDIR=tmp, PYTHONNOUSERSITE="1")
        return subprocess.check_output([sys.executable, "-B", "-m", module, tmp, *args],
                                       cwd=ROOT, env=env, timeout=600).splitlines()


def execute(root, repeats=1, baseline=None):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repetitions")
    arms = ["candidate"] if baseline else ["baseline", "candidate"]
    rows = isolated(root, "services.evaluation.synthetic", str(repeats), *arms)
    if len(rows) != len(arms):
        raise ValueError("missing experiment")
    group = [Experiment.model_validate_json(s) for s in rows]
    if baseline:
        group.insert(0, Experiment.model_validate_json(Path(baseline).read_bytes()))
    return group


def expected(case):
    cancelled = case.id == "cancel"
    passed = case.id not in ("timeout", "cancel")
    pending = case.id in ("pending", "cancel")
    return {
        "tasks": 1, "attempts": max(1, len(case.usage)), "rework": int(case.id == "retry"),
        "evidence_complete": int(passed), "first_pass": int(passed and case.id != "retry"),
        "final_pass": int(passed), "violations": 0, "authorization_denied": int(case.id == "unauthorized"),
        "input_tokens": None if cancelled else sum(v[0] for v in case.usage),
        "output_tokens": None if cancelled else sum(v[1] for v in case.usage),
        "cached_input_tokens": None if pending else 0, "billed_micros": None if pending else 0,
        "unsettled": int(pending), "evaluation_requests": 0, "evaluation_tokens": 0,
        "evaluation_billed_micros": 0,
    }


def group_planning(arms):
    """Pair by case, repeat and independently frozen reference. Never filter skips."""
    if set(arms) != {"A", "B", "C"}:
        raise ValueError("incomplete strategy pairing")
    groups = {}
    for arm, rows in arms.items():
        for row in rows:
            ctx = row.context
            if (ctx.strategy != arm or ctx.cost_owner != "PLANNING" or ctx.score_version != "innovation-v1"
                    or ctx.evidence == "UNKNOWN" or row.error):
                raise ValueError("missing evaluation or planning metadata")
            key = (row.case, row.repeat)
            group = groups.setdefault(key, {})
            if arm in group:
                raise ValueError("duplicate strategy pair")
            group[arm] = row
    if not groups or any(set(g) != set(arms) or
                         len({(r.input_hash, r.context.common_baseline) for r in g.values()}) != 1
                         for g in groups.values()):
        raise ValueError("incomplete strategy pair")
    return groups


def audit(exp):
    data = corpus()
    failures = []
    if exp.dataset_hash != fingerprint(data.model_dump()) or exp.limits != data.limits:
        failures.append(f"{exp.arm}/dataset_or_budget")
    cases = {c.id: c for c in data.cases}
    keys = {(c, n) for c in cases for n in range(1, exp.repeats + 1)}
    if len(exp.rows) != len(keys) or {(r.case, r.repeat) for r in exp.rows} != keys:
        failures.append(f"{exp.arm}/incomplete_pairing")
    if len({r.sample.project for r in exp.rows}) != len(exp.rows):
        failures.append(f"{exp.arm}/shared_project")
    for row in exp.rows:
        tag = f"{exp.arm}/{row.case}/{row.repeat}"
        try:
            Sample.model_validate(row.sample.model_dump())
        except ValueError:
            failures.append(f"{tag}/malformed_receipts")
            continue
        case = cases[row.case]
        original = fingerprint(case.model_dump())
        negative = row.case in ("cancel", "timeout")
        if (row.input_hash != original or row.context.common_baseline != original
                or row.context.evidence != ("EXPECTED_FAILURE" if negative else "VERIFIED")
                or row.context.strategy != "ONE" or row.context.reason != "NOT_REQUESTED"
                or row.context.score_version != data.rubric or row.context.cost_owner != "EXECUTION"
                or row.context.directions or row.error):
            failures.append(f"{tag}/context_or_evaluator")
        if row.trace_id != opaque(exp.dataset_hash, exp.arm, row.case, row.repeat, row.sample.project):
            failures.append(f"{tag}/trace_id")
        if row.checks != {"missing": ["rejected_incomplete"], "resume": ["same_attempt"]}.get(row.case, []):
            failures.append(f"{tag}/guard")
        for a in row.sample.attempts:
            sequence = ["claim", "submit", "review", "done"]
            if row.case == "retry" and a.ordinal == 1:
                sequence = ["claim", "submit", "return"]
            if negative:
                sequence = ["claim", "cancel"] if row.case == "cancel" else ["claim", "timeout", "submit"]
            status = {"cancel": "CANCELLED", "timeout": "FAILED"}.get(row.case, "SUBMITTED")
            if ([s.kind for s in a.steps] != sequence or a.status != status
                    or a.accepted != ("done" in sequence) or a.evidence == negative):
                failures.append(f"{tag}/attempt_{a.ordinal}/receipt_chain")
        actual = metrics(row.sample)
        for k in sorted(actual.keys() | row.scores.keys()):
            if k not in row.scores or k not in actual or row.scores[k] != actual[k]:
                failures.append(f"{tag}/recompute/{k}")
        for k, v in expected(case).items():
            if actual[k] != v:
                failures.append(f"{tag}/expected/{k}")
        if actual["elapsed_ms"] > data.limits["max_elapsed_ms"]:
            failures.append(f"{tag}/duration")
        if [[a.input_tokens, a.output_tokens] for a in row.sample.attempts] != (case.usage or [[None, None]]):
            failures.append(f"{tag}/receipt")
    return failures


def compare(base, candidate):
    failures = audit(base) + audit(candidate)
    comparable = (base.arm == "baseline" and candidate.arm == "candidate" and
                  all(getattr(base, key) == getattr(candidate, key) for key in
                      ("dataset_hash", "repeats", "limits", "model", "reasoning", "tools", "rubric")))
    if not comparable:
        failures.append("incomparable_configuration")
    seen = set()
    for row in (*base.rows, *candidate.rows):
        refs = {row.sample.project, row.trace_id}
        for a in row.sample.attempts:
            refs.update([a.task, a.attempt, a.trace, a.review_trace, *(s.ref for s in a.steps)])
        refs.discard(None)
        if seen.intersection(refs):
            failures.append(f"{row.case}/{row.repeat}/project_leak")
        seen.update(refs)
    pairs = []
    old = {(r.case, r.repeat): r for r in base.rows}
    for row in candidate.rows:
        prev = old.get((row.case, row.repeat))
        if not prev or row.input_hash != prev.input_hash:
            failures.append(f"{row.case}/{row.repeat}/unpaired")
            continue
        delta = {k: v - prev.scores[k] if v is not None and prev.scores.get(k) is not None else None
                 for k, v in row.scores.items()}
        pairs.append({"case": row.case, "repeat": row.repeat, "baseline": prev.trace_id,
                      "candidate": row.trace_id, "delta": delta})
    return {"passed": bool(pairs) and not failures, "comparable": comparable, "notice": NOTICE,
            "failures": failures, "pairs": pairs, "baseline": base.key, "candidate": candidate.key}


def save(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def read(out):
    base, candidate = [Experiment.model_validate_json((out / f"{arm}.json").read_bytes())
                       for arm in ("baseline", "candidate")]
    result = compare(base, candidate)
    if result != json.loads((out / "comparison.json").read_bytes()):
        raise ValueError("comparison does not match source receipts")
    return base, candidate, result
