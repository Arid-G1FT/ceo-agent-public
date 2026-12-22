"""Pure, bounded offline evaluators. Family data never names a Python module, file to import, or command."""
import json
import re
from pathlib import Path

from services.control_plane.learning import digest


MAX_BYTES = 16_384
FORMAT = "kernel-rule-candidate/v1"
# Builtins pin the reviewed public definition, not a path chosen by the candidate.
BUILTINS = {"work-triage/v1": ("work-triage-v1.json", "4442b63d243c347377305c8ba10f4afc9ed479c3af9401a7905c691edf39b6d5")}
ATOM = re.compile(r"[a-z][a-z0-9_-]{0,31}")
FAMILY_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}/v[1-9][0-9]{0,2}")
SHA = re.compile(r"[0-9a-f]{64}")


def require(condition):
    if not condition:
        raise ValueError("invalid bounded learning family or proposal")


def read_json_file(path):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            require(k not in obj)
            obj[k] = v
        return obj
    require(path.is_file() and not path.is_symlink())
    with path.open("rb") as src:
        raw = src.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES)
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("input nested too deeply") from None


def obj(value, fields):
    require(isinstance(value, dict) and set(value) == set(fields))


def atom(value):
    require(isinstance(value, str) and ATOM.fullmatch(value))
    return value


def atoms(values, limit):
    require(isinstance(values, list) and 1 <= len(values) <= limit)
    require(len({atom(v) for v in values}) == len(values))
    return values


def inputs(value, features, *, full):
    require(isinstance(value, dict) and 1 <= len(value) <= len(features))
    require(all(k in features and isinstance(v, str) and v in features[k] for k, v in value.items()))
    require(not full or value.keys() == features.keys())


def program(value, features, labels):
    obj(value, ("rules", "otherwise"))
    require(value["otherwise"] in labels)
    rules = value["rules"]
    require(isinstance(rules, list) and len(rules) <= 32)
    for rule in rules:
        obj(rule, ("when", "then"))
        require(rule["then"] in labels)
        inputs(rule["when"], features, full=False)


def predict(program, row):
    for rule in program["rules"]:
        if all(row[k] == v for k, v in rule["when"].items()):
            return rule["then"]
    return program["otherwise"]


def enum_rules(family, candidate):
    """Run a typed decision table. Only release/custodian data may supply labels, partitions and baseline."""
    obj(family, ("format", "id", "adapter", "features", "labels", "group_by", "baseline", "development", "holdout"))
    require(family["format"] == "kernel-eval-family/v1")
    features = family["features"]
    require(isinstance(features, dict) and 1 <= len(features) <= 8)
    for key, allowed in features.items():
        atom(key)
        atoms(allowed, 16)
    labels = atoms(family["labels"], 16)
    group_by = atoms(family["group_by"], len(features))
    require(all(key in features for key in group_by))
    baseline, proposed = family["baseline"], candidate["program"]
    for variant in (baseline, proposed):
        program(variant, features, labels)
    ids, rows, groups = set(), set(), set()
    counts = {}
    regression = False
    development_repairs, independent_repairs = set(), 0
    for partition in ("development", "holdout"):
        cases = family[partition]
        require(isinstance(cases, list) and len(cases) <= 64)
        require(cases or partition == "holdout")
        before = after = 0
        for case in cases:
            obj(case, ("id", "inputs", "expected"))
            cid, row, expected = atom(case["id"]), case["inputs"], case["expected"]
            inputs(row, features, full=True)
            require(expected in labels)
            frozen = tuple(sorted(row.items()))
            group = tuple(row[key] for key in group_by)
            require(cid not in ids and frozen not in rows)
            if partition == "development":
                groups.add(group)
            else:
                require(group not in groups)  # equivalent family cannot cross the partition
            ids.add(cid)
            rows.add(frozen)
            baseline_label, candidate_label = (predict(v, row) for v in (baseline, proposed))
            old, new = baseline_label == expected, candidate_label == expected
            # Conservatively discount a repair already exhibited during development, even if an
            # irrelevant enum feature changed its declared group. Such a replay still has to pass.
            if not old and new:
                repair = (baseline_label, candidate_label)
                if partition == "development":
                    development_repairs.add(repair)
                elif repair not in development_repairs:
                    independent_repairs += 1
            before += old
            after += new
            regression |= old and not new
        counts[partition] = {"total": len(cases), "before": before, "after": after}
    seen = atoms(candidate["development_cases"], 64)
    require(set(seen) == {case["id"] for case in family["development"]})
    dev, test = counts["development"], counts["holdout"]
    gain = (test["after"] > test["before"] and test["after"] == test["total"] and
            dev["after"] == dev["total"] and independent_repairs > 0 and not regression)
    status = ("INSUFFICIENT_INDEPENDENT_CASES" if not test["total"] else
              "IMPROVED_ON_DECLARED_FIXTURE" if gain else "NOT_PROMOTED")
    return {"status": status, "development": dev, "holdout": test, "distinct_holdout_repairs": independent_repairs, "regressed": regression}


# Extension point for separately reviewed finite interpreters; no dynamic imports or plugin discovery.
EVALUATORS = {"ordered-enum-rules/v1": enum_rules}


def score_family(candidate, family_file=None, expected_digest=None):
    obj(candidate, ("format", "family", "family_sha256", "development_cases", "program"))
    fid = candidate["family"]
    require(candidate["format"] == FORMAT and isinstance(fid, str) and FAMILY_ID.fullmatch(fid))
    supplied = candidate["family_sha256"]
    require(isinstance(supplied, str) and SHA.fullmatch(supplied))
    builtin = BUILTINS.get(fid)
    if family_file is None:
        require(builtin is not None and expected_digest is None)
        fname, expected_digest = builtin
        family_file = Path(__file__).with_name("learning_fixtures") / fname
    else:
        # A custom family requires a separately supplied custodian pin, not a self-asserted candidate hash.
        require(isinstance(expected_digest, str) and SHA.fullmatch(expected_digest))
    family = read_json_file(family_file)
    require(isinstance(family, dict) and family.get("id") == fid)
    require(digest(family) == expected_digest == supplied and (not builtin or supplied == builtin[1]))
    adapter = family.get("adapter")
    require(isinstance(adapter, str) and adapter in EVALUATORS)
    result = EVALUATORS[adapter](family, candidate)
    return {**result, "adapter": adapter, "family": fid, "suite_digest": supplied,
            "candidate_digest": digest(candidate), "publication": "NOT_SUPPORTED_BY_OFFLINE_EVALUATOR",
            "adoption": "NOT_OBSERVED", "production_effect": "UNKNOWN", "custodian_blind_holdout": "NOT_VERIFIED"}
