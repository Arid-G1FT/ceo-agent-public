#!/usr/bin/env python3
"""Verify SHA-256 hashes of protected files against baseline."""

import hashlib
import sys
from pathlib import Path


def compute_sha256(filepath: Path) -> str:
    """Compute SHA-256 hash of a file."""
    sha256 = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    return sha256.hexdigest().upper()


def main():
    workspace = Path(__file__).resolve().parent.parent.parent
    baseline_file = workspace / "ceo-agent-v1" / "docs" / "protected-files.txt"

    if not baseline_file.exists():
        print(f"ERROR: Baseline file not found: {baseline_file}")
        sys.exit(1)

    results = []
    mismatches = []
    missing = []

    with open(baseline_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            if len(parts) != 2:
                continue
            rel_path, expected_hash = parts
            filepath = workspace / rel_path
            if not filepath.exists():
                missing.append(rel_path)
                results.append((rel_path, expected_hash, "MISSING", "❌"))
                continue
            actual_hash = compute_sha256(filepath)
            if actual_hash == expected_hash:
                results.append((rel_path, expected_hash, actual_hash, "✅"))
            else:
                mismatches.append(rel_path)
                results.append((rel_path, expected_hash, actual_hash, "❌"))

    # Print results
    print("=" * 80)
    print("Protected Files SHA-256 Verification Report")
    print("=" * 80)
    print(f"Workspace: {workspace}")
    print(f"Baseline:  {baseline_file}")
    print(f"Total:     {len(results)} files")
    print(f"Matched:   {len(results) - len(mismatches) - len(missing)}")
    print(f"Mismatched:{len(mismatches)}")
    print(f"Missing:   {len(missing)}")
    print("=" * 80)

    for rel_path, expected, actual, status in results:
        marker = "PASS" if status == "✅" else "FAIL"
        print(f"[{marker}] {rel_path}")
        if status == "❌":
            print(f"   Expected: {expected}")
            print(f"   Actual:   {actual}")

    print("=" * 80)
    if mismatches or missing:
        print("RESULT: FAIL")
        sys.exit(1)
    else:
        print("RESULT: PASS")
        sys.exit(0)


if __name__ == "__main__":
    main()
