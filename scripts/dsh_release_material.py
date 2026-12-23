"""Describe the *exact* first-party desktop outputs. This manifest is not itself authority."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

SCHEMA = "CEO_DESKTOP_ARTIFACTS_V1"
ROOT = Path(__file__).resolve().parents[1]
PRESENTER = "build/owner_consent.exe"
WEB = "apps/web/dist"


def need(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def file_ok(p):
    need(p.is_absolute() and p.resolve(strict=True) == p and p.is_file() and p.stat().st_nlink == 1,
         "regular original release file required")


def inventory(root, build):
    need(type(build) is str and re.fullmatch(r"[a-f0-9]{40}", build), "full source commit required")
    dist = root / WEB
    need(dist.resolve(strict=True) == dist and dist.is_dir(), "original compiled UI required")
    files = [root / PRESENTER]
    for p in dist.rglob("*"):
        need(p.resolve(strict=True) == p and not p.is_symlink(), "redirected UI material")
        if p.is_dir():
            continue
        files.append(p)
    need(dist / "index.html" in files and 2 < len(files) <= 2048, "incomplete release material")
    entries = {}
    for p in sorted(files):
        file_ok(p)
        name = p.relative_to(root).as_posix()
        need(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", part) for part in name.split("/")),
             "unsupported release filename")
        entries[name] = digest(p)
    need(len({k.casefold() for k in entries}) == len(entries), "ambiguous file on Windows")
    return {"schema": SCHEMA, "repository": "Arid-G1FT/ceo-agent-public", "build": build, "files": entries}


def encoded(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)+"\n").encode("ascii")


def head(root):
    return subprocess.check_output(["git", "--no-replace-objects", "-C", str(root), "rev-parse", "HEAD"],
                                   text=True).strip()


def main():
    parser = argparse.ArgumentParser(description="Record first-party artifacts for the separate official attestation job")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = encoded(inventory(ROOT, head(ROOT)))
    with args.output.open("xb") as dst:
        dst.write(data)


if __name__ == "__main__":
    main()
