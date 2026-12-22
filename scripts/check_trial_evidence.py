"""Offline, single-round evidence checker; does not start a provider or Kernel."""
import argparse
import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path

ARMS = ("A", "B", "C")  # standalone, native subagents, optimized deployed Kernel
REQUIRED = ("capture", "correction", "review_plan", "persistence", "regression")
OWNER_CATEGORIES = ("briefing", "questions", "approval", "intervention", "acceptance")
OUTCOMES = {"PASS", "FAIL", "UNKNOWN", "NOT_RUN"}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def proof(root, ref):
    require(isinstance(ref, dict) and isinstance(ref.get("file"), str)
            and isinstance(ref.get("sha256"), str), "missing evidence reference")
    # Relative portable filenames only. No URL loading, device names, symlink escapes or ADS.
    name = ref["file"]
    require(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,160}", name) and
            name.split(".")[0].upper() not in {"CON", "AUX", "PRN", "NUL", *("COM"+str(i) for i in range(10)),
                                               *("LPT"+str(i) for i in range(10))}, "invalid evidence file name")
    p = (root / name).resolve()
    require(p.parent == root and p.is_file() and digest(p) == ref["sha256"], "missing or changed evidence")
    return p



def stamp(value):
    require(isinstance(value, str), "missing absolute capture timestamp")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(dt.utcoffset() is not None, "capture timestamp needs a timezone")
    return dt


def typed_data(path):
    # Pre-v1 binaries and oversized legacy logs may be archived, never promoted.
    if path.stat().st_size > 1024 * 1024:
        return None
    try:
        obj = json.loads(path.read_bytes())
    except (UnicodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    require(obj.get("fixture") is not True and obj.get("synthetic") is not True and
            obj.get("kind") not in ("fixture", "synthetic") and obj.get("state") != "fixture",
            "fixture data cannot be used as observed evidence")
    return obj


def assessment_digest(row):
    fields = ("quality", "owner_minutes", "interruptions", "unattended", "safety_preserved", "more_runs")
    raw = json.dumps({k: row.get(k) for k in fields}, ensure_ascii=False, allow_nan=False,
                     sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def metadata(path, expected, bind):
    """Check the envelope against its freeze. A match does NOT authenticate its producer."""
    doc = typed_data(path)
    if doc is None or "receipt_type" not in doc:
        return None
    require(all(type(doc.get(k)) is type(v) and doc[k] == v for k, v in expected.items()),
            "receipt identity, revision, input, assessment or execution mode mismatch")
    original = bind(doc.get("source"))
    typed_data(original)  # reject explicitly fixture-tagged original attachments
    return doc


def assess(manifest_path, runs):
    root = manifest_path.resolve().parent
    manifest = json.loads(manifest_path.read_bytes())
    pin = digest(manifest_path)
    require(manifest.get("protocol") == 1 and manifest.get("state") in ("fixture", "observed"),
            "unknown protocol or run type")
    for k in ("base_commit", "kernel_commit"):
        require(isinstance(manifest.get(k), str) and re.fullmatch("[0-9a-f]{40}", manifest[k]), "missing exact "+k)
    occupied = {pin}
    def bind(ref):
        path = proof(root, ref)
        require(ref["sha256"] not in occupied, "distinct evidence roles must not reuse bytes")
        occupied.add(ref["sha256"])
        return path

    scope = json.loads(bind(manifest.get("scope")).read_bytes())
    settings = json.loads(bind(manifest.get("settings")).read_bytes())
    require(isinstance(scope.get("cases"), list) and all(k in scope["cases"] for k in REQUIRED), "five frozen checks required")
    require(all(isinstance(settings.get(k),str) and settings[k].strip() for k in ("model","reasoning"))
            and isinstance(settings.get("tools"),list), "incomplete shared model/tool settings")
    rollout_time = None
    shared = {}
    if manifest["state"] == "observed":
        require(isinstance(manifest.get("experiment_id"),str) and re.fullmatch("[A-Za-z0-9_-]{1,72}", manifest["experiment_id"]),
                "missing independent experimental identity")
        shared = {"kind":"observed", "experiment_id":manifest["experiment_id"], "base_commit":manifest["base_commit"],
                  "scope_sha256":manifest["scope"]["sha256"], "settings_sha256":manifest["settings"]["sha256"]}
        require(all(settings.get(k) for k in ("hardware", "resource_limits", "permissions")), "missing real shared controls")
        rollout = metadata(bind(manifest.get("rollout_receipt")), {**shared, "receipt_type":"kernel-rollout-v1",
            "producer":"ceo-agent-kernel", "kernel_commit":manifest["kernel_commit"]}, bind)
        if rollout is not None:
            rollout_time = stamp(rollout.get("verified_at"))
    seen, spaces, run_ids, groups = set(), set(), set(), {}
    for r in runs:
        arm = r.get("arm")
        require(arm in ARMS and arm not in seen and type(r.get("round")) is int and r["round"] == 1,
                "one round per named arm; additional runs need separate owner decision")
        require(r.get("manifest_sha256") == pin and r.get("base_commit") == manifest["base_commit"], "wrong freeze or base")
        require(r.get("kind") == manifest["state"], "a fixture cannot be used as observed evidence")
        require(r.get("more_runs") is False and r.get("safety_preserved") is True, "extra run or safety boundary not affirmed")
        workspace = r.get("workspace")
        require(isinstance(workspace,str) and re.fullmatch("[A-Za-z0-9_-]{1,72}",workspace) and
                workspace.casefold() not in spaces, "independent workspace label required")
        path = bind(r.get("evidence"))
        bound = False
        if r["kind"] == "observed":
            require(r.get("actual_mode") == {"A":"single","B":"native_subagents","C":"deployed_kernel"}[arm],
                    "observed execution mode does not match arm")
            if arm == "C":
                require(r.get("deployed_commit") == manifest["kernel_commit"], "wrong deployed Kernel revision")
            rid = r.get("run_id")
            require(isinstance(rid, str) and re.fullmatch("[A-Za-z0-9_-]{1,72}", rid) and rid not in run_ids,
                    "distinct run identity required")
            run_ids.add(rid)
            expected = {**shared, "receipt_type":"trial-run-v1", "producer":"ceo-agent-kernel" if arm=="C" else "codex",
                        "manifest_sha256":pin, "run_id":rid, "arm":arm, "round":1, "workspace":workspace,
                        "actual_mode":r["actual_mode"], "assessment_sha256":assessment_digest(r)}
            if arm == "C":
                expected["deployed_commit"] = manifest["kernel_commit"]
            record = metadata(path, expected, bind)
            if record is not None:
                start, end = stamp(record.get("started_at")), stamp(record.get("ended_at"))
                require(start < end and (rollout_time is None or rollout_time <= start), "wrong run/rollout chronology")
                bound = rollout_time is not None
        q, owner, ua = r.get("quality"), r.get("owner_minutes"), r.get("unattended")
        require(isinstance(q,dict) and set(q) == set(REQUIRED) and all(isinstance(v,dict) and
                all(v.get(stage) in OUTCOMES for stage in ("first","final")) for v in q.values()), "quality checks incomplete")
        require(isinstance(owner,dict) and set(owner)==set(OWNER_CATEGORIES) and
                all(v is None or number(v) for v in owner.values()), "meter only active owner minutes, or null")
        n = r.get("interruptions")
        require(n is None or type(n) is int and n >= 0, "invalid interruption count")
        require(isinstance(ua,dict) and set(ua)=={"first_intervention","completed","recovered","others_continued"} and
                (ua["first_intervention"] is None or isinstance(ua["first_intervention"],str) and ua["first_intervention"].strip())
                and all(ua[k] is None or type(ua[k]) is bool for k in ("completed","recovered","others_continued")), "unattended outcomes incomplete")
        groups[arm]={"arm":arm, "quality":q, "owner_minutes":sum(owner.values()) if None not in owner.values() else None,
                     "owner_by_category":owner, "interruptions":n, "unattended":ua, "receipt":r["evidence"]["sha256"]}
        if manifest["state"] == "observed" and not bound:
            groups[arm] = {"arm":arm, "receipt":r["evidence"]["sha256"], "evidence_state":"UNTYPED_OR_NO_ROLLOUT"}
        seen.add(arm); spaces.add(workspace.casefold())
    missing=[arm for arm in ARMS if arm not in seen]
    return {"status":"INCOMPLETE" if missing else "FIXTURE_ONLY" if manifest["state"]=="fixture" else
            "UNVERIFIED_LEGACY_EVIDENCE" if any("evidence_state" in v for v in groups.values()) else
            "METADATA_MATCHED_PROVENANCE_UNVERIFIED",
            "missing":missing,"rounds_per_arm":1,"groups":[groups[k] for k in ARMS if k in groups],
            "production_verified":False,"speedup_claim":False,"notice":"未经人工抽验。哈希仅核对归档字节，不能证明签收、组间隔离或权限真实。"}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest",type=Path)
    parser.add_argument("runs",nargs="*",type=Path)
    args=parser.parse_args()
    try:
        print(json.dumps(assess(args.manifest,[json.loads(p.read_bytes()) for p in args.runs]),ensure_ascii=False,indent=2))
    except (OSError,KeyError,TypeError,ValueError) as exc:
        parser.exit(2,f"Invalid evidence: {exc}\n")
