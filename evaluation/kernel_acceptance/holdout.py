"""Offline custodian utility. Publishes nothing; a digest match is not independent acceptance."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

from scripts.check_trial_evidence import digest
from .run import HERE, ROOT, PIN, read_frozen, revision


def require(value, message):
    if not value:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(value, size=64):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{%s}" % size, value)


def private_path(path):
    path = path.resolve()
    require(not path.is_relative_to(ROOT), "Keep custody files outside the checkout.")
    return path


def pair(inputs, rubric):
    a, b = (private_path(p) for p in (inputs, rubric))
    require(all(p.is_file() and p.stat().st_size > 0 for p in (a, b)), "Both independent files must exist and be nonempty.")
    a, b = digest(a), digest(b)
    require(a != b, "Input and rubric must be distinct evidence.")
    return {"input_sha256": a, "rubric_sha256": b}


def store(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")
    return digest(path)


def read(path, pin, kind):
    require(sha(pin) and digest(path) == pin, "Receipt no longer matches the externally retained digest.")
    row = json.loads(path.read_bytes())
    require(row["schema"] == 1 and row["type"] == kind and row["protocol_sha256"] == PIN,
            "Incompatible custody receipt.")
    return row


def seal(directory, inputs, rubric):
    read_frozen(HERE / "protocol-v1.json")
    directory = private_path(directory)
    original = pair(inputs, rubric)
    directory.mkdir(exist_ok=False)
    return store(directory / "seal.json", {"schema": 1, "type": "sealed", "protocol_sha256": PIN,
                 "sealed_at": now(), **original})


def lock(directory, seal_sha, component_args):
    directory = private_path(directory)
    sealed = read(directory / "seal.json", seal_sha, "sealed")
    components = {}
    for field in component_args:
        label, sep, commit = field.partition("=")
        require(sep and label in ("A", "B", "C", "D", "E") and label not in components and sha(commit, 40),
                "Each A-E component needs exactly one accepted merge commit.")
        components[label] = commit
    require(set(components) == set("ABCDE"), "Missing accepted component revision(s).")
    require(not revision("status", "--porcelain"), "Candidate checkout must be clean.")
    candidate = revision("rev-parse", "HEAD")
    for commit in components.values():
        subprocess.run(["git", "merge-base", "--is-ancestor", commit, candidate], cwd=ROOT, check=True)
    at = now()
    require(sealed["sealed_at"] <= at, "Seal timestamp is in the future.")
    return store(directory / "candidate.json", {"schema": 1, "type": "candidate", "protocol_sha256": PIN,
                 "seal_sha256": seal_sha, "revision": candidate, "components": components, "locked_at": at})


def reveal(directory, seal_sha, candidate_sha, inputs, rubric):
    directory = private_path(directory)
    sealed = read(directory / "seal.json", seal_sha, "sealed")
    locked = read(directory / "candidate.json", candidate_sha, "candidate")
    require(locked["seal_sha256"] == seal_sha and revision("rev-parse", "HEAD") == locked["revision"] and
            not revision("status", "--porcelain"), "Candidate checkout changed since its freeze.")
    at = now()
    require(sealed["sealed_at"] <= locked["locked_at"] <= at, "Unexpected custody order.")
    # This is a reveal attempt. A mismatch consumes this case rather than silently allowing a retry.
    target = directory / "reveal.json"
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        receipt = {"schema": 1, "type": "reveal", "protocol_sha256": PIN, "seal_sha256": seal_sha,
                   "candidate_sha256": candidate_sha, "opened_at": at, "status": "INTERRUPTED",
                   "independent_custody_verified": False, "scored": False}
        def write():
            stream.seek(0)
            json.dump(receipt, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.truncate()
            stream.flush()
        write()
        try:
            supplied = pair(inputs, rubric)
            match = all(sealed[k] == v for k, v in supplied.items())
            receipt["status"] = "DIGEST_MATCHED_NOT_SCORED" if match else "REVEAL_MISMATCH"
        except (OSError, ValueError):
            receipt["status"] = "REVEAL_INPUT_ERROR"
            write()
            raise
        write()
    require(match, "Input/rubric did not match; failure retained, fresh holdout required.")
    return digest(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("seal", "lock", "reveal"):
        command = verbs.add_parser(verb)
        command.add_argument("--dir", type=Path, required=True, help="external one-case custody directory")
        if verb != "lock":
            command.add_argument("--inputs", type=Path, required=True)
            command.add_argument("--rubric", type=Path, required=True)
        if verb != "seal":
            command.add_argument("--seal-sha", required=True, help="digest retained independently at seal time")
        if verb == "lock":
            command.add_argument("--component", action="append", required=True, help="repeat A..E=accepted merge SHA")
        if verb == "reveal":
            command.add_argument("--candidate-sha", required=True, help="external digest of candidate.json")
    args = parser.parse_args()
    try:
        if args.verb == "seal":
            checksum = seal(args.dir, args.inputs, args.rubric)
        elif args.verb == "lock":
            checksum = lock(args.dir, args.seal_sha, args.component)
        else:
            checksum = reveal(args.dir, args.seal_sha, args.candidate_sha, args.inputs, args.rubric)
        print(json.dumps({"operation": args.verb, "receipt_sha256": checksum, "scored": False}))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Custody operation failed: {exc}\n")


if __name__ == "__main__":
    main()
