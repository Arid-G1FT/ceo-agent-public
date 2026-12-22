"""Collect the approved UTF-8 files from one owned Run's verified delivery."""
import hashlib
import json
import re
from urllib.parse import quote

from packages.contracts.deerflow import OUTPUT_TYPES, output_files
from packages.contracts.deerflow_context import OUTPUTS
from packages.contracts.secrets import contains_secret


MAX_CHARS = 200_000  # ArtifactSubmission.content


def collect_outputs(gateway, run, names, policy=None, *, retained=None):
    names = output_files(names)
    retained = {} if retained is None else retained
    if (not isinstance(retained, dict) or not retained.keys() <= set(names)
            or (retained and (not policy or not retained.keys() <= policy.keys()))
            or any(not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value) for value in retained.values())):
        raise ValueError("Invalid retained report file proof")
    paths = [OUTPUTS + name for name in names]
    new_paths = [path for name, path in zip(names, paths) if name not in retained]
    thread = f"/api/threads/{run['thread_id']}"
    base = f"{thread}/runs/{run['run_id']}"
    rows = gateway._request("GET", base + "/events?event_types=run.delivery&limit=2")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("Expected one Run delivery")
    row = rows[0]
    verdict = row.get("content")
    if (row.get("thread_id") != run["thread_id"] or row.get("run_id") != run["run_id"]
            or row.get("event_type") != "run.delivery" or not isinstance(verdict, dict)
            or verdict.get("satisfied") is not True or not isinstance(verdict.get("matched_paths"), list)
            or not all(path in verdict["matched_paths"] for path in new_paths)):
        raise ValueError("Approved files missing from the owned Run delivery")
    digest = hashlib.sha256(json.dumps(verdict, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    if row.get("content_sha256") != digest:
        raise ValueError("Run delivery digest mismatch")
    snapshot = gateway._request("GET", base + "/workspace-changes?include_diff=false")
    if not isinstance(snapshot, dict) or snapshot.get("available") is not True or not isinstance(snapshot.get("files"), list):
        raise ValueError("Missing Run workspace changes")
    manifest = []
    for name, path in zip(names, paths):
        matches = [f for f in snapshot["files"] if isinstance(f, dict) and f.get("path") == path]
        if name in retained:
            if matches:
                raise ValueError("The successor Run changed a previously verified report output")
            manifest.append((name, path, policy[name]["max_bytes"], retained[name], True))
            continue
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous file in owned Run")
        item = matches[0]
        if (item.get("root") != "outputs" or item.get("status") not in ("created", "modified")
                or any(item.get(flag) is not False for flag in ("binary", "sensitive", "symlink"))
                or not re.fullmatch("[0-9a-f]{64}", item.get("sha256_after") or "")
                or type(item.get("size_after")) is not int or not 0 < item["size_after"] <= MAX_CHARS * 4):
            raise ValueError("Unverified UTF-8 output metadata")
        if policy and item["size_after"] > policy[name]["max_bytes"]:
            raise ValueError("Artifact exceeds its approved byte limit")
        manifest.append((name, path, item["size_after"], item["sha256_after"], False))
    outputs = []
    for name, path, size, expected, old in manifest:
        raw = gateway._request("GET", f"{thread}/artifacts{quote(path, safe='/')}?download=true", byte_limit=size)
        if not 0 < len(raw) <= size or (not old and len(raw) != size) or hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Artifact bytes differ from Run snapshot")
        content = raw.decode("utf-8", errors="strict")
        if len(content) > MAX_CHARS or "\x00" in content or contains_secret(content):
            raise ValueError("Output exceeds the text contract or contains restricted content")
        content_type = OUTPUT_TYPES["." + name.rsplit(".", 1)[-1].lower()]
        outputs.append(({"name": name, "content": content, "content_type": content_type}, expected))
    return outputs
