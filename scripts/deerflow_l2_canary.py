"""Check five bounded surfaces of one synthetic a7 Broker run for its credential marker."""

from base64 import b64decode
from hashlib import sha256
from itertools import islice
from pathlib import Path
import re
from time import monotonic
from uuid import uuid4

from scripts.master_deerflow_l2_release_probe import (
    CONTAINER_PYTHON, CONTEXT, EVIDENCE, IMAGE_ID, MAX_ARCHIVE_BYTES,
    _document, _hash, _regular_file, _require, verify_build_context,
)


_MIB = 1 << 20
_MANIFEST_MAX = 256 * 1024
_MARKER = re.compile(rb"sk-l2-canary-[0-9a-f]{32}")
_IDENTIFIER = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_CLI_RECORD = re.compile(r"((?:business|cleanup)-[0-9a-f]{32})\.(reserved|result|usage)\.json")
_CLI_RESULT_FIELDS = {"argv", "returncode", "error", "stdin_bytes", "stdin_sha256",
                      "stdout_bytes", "stdout_sha256", "stderr_bytes", "stderr_sha256"}
_EMPTY_SHA256 = sha256(b"").hexdigest()
_HOST_RECORDS = {
    "entry-bootstrap.json", "kernel-container-closure.json", "kernel-result.json", "readiness.json",
    "summary.json", "watchdog-ready.json", "watchdog-receipt.json", "watchdog-spec.json", "watchdog-stop.json",
}

# Fixed diagnostic program. Only the SHA-256 of the fresh marker crosses stdin.
_NATIVE = br"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re

pattern = re.compile(rb"sk-l2-canary-[0-9a-f]{32}")

def read(path, limit):
    with path.open("rb") as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        raise ValueError("diagnostic input too large")
    return value

def check(marker_sha256):
    def found(value):
        return any(sha256(candidate[0]).hexdigest() == marker_sha256 for candidate in pattern.finditer(value))

    base = Path("/opt/ceo")
    raw = read(base / "context-manifest.json", 1 << 18)
    files = json.loads(raw)["files"]
    if not isinstance(files, list) or not 2 <= len(files) <= 128:
        raise ValueError("invalid baked manifest")
    image = {"checked": 1, "found": found(raw)}
    for item in files:
        name = item["path"]
        if name == "Dockerfile":
            continue
        if not re.fullmatch(r"payload/(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name):
            raise ValueError("invalid baked payload path")
        value = read(base / name.removeprefix("payload/"), 1 << 20)
        if len(value) != item["bytes"] or sha256(value).hexdigest() != item["sha256"]:
            raise ValueError("baked payload changed")
        image["checked"] += 1
        image["found"] |= found(value)
    for name in ("deerflow-config.json", "deerflow-config-checkpoint-sales-fixture.json",
                 "deerflow-config-text-broker.json", "checkpoint-schema.json"):
        value = read(base / name, 1 << 20)
        if not value:
            raise ValueError("missing baked configuration")
        image["checked"] += 1
        image["found"] |= found(value)
    pid_one_env = read(Path("/proc/1/environ"), 1 << 16)
    own_environment = tuple(os.environb.items())
    if not pid_one_env or not own_environment or sum(len(k) + len(v) for k, v in own_environment) > 1 << 16:
        raise ValueError("invalid container environment observation")
    env_found = found(pid_one_env) or any(found(k) or found(v) for k, v in own_environment)
    gateway_log = read(Path("/work/gateway.log"), 1 << 20)
    return {"canary_sha256": marker_sha256, "manifest_sha256": sha256(raw).hexdigest(),
            "checks": {"image": image, "env": {"checked": 2, "found": env_found},
                       "log": {"checked": 1, "found": found(gateway_log)}}}
"""


def new_canary():
    return b"sk-l2-canary-" + uuid4().hex.encode("ascii")


def _marker_digest(canary):
    _require(type(canary) is bytes and _MARKER.fullmatch(canary) is not None, "Invalid synthetic credential marker")
    return sha256(canary).hexdigest()


def _native_checks(native, canary_sha256):
    _require(isinstance(native, dict) and set(native) == {"canary_sha256", "manifest_sha256", "checks"}
             and native["canary_sha256"] == canary_sha256 and _hash(native["manifest_sha256"]),
             "Container diagnostic did not bind the marker and manifest")
    checks = native["checks"]
    _require(isinstance(checks, dict) and set(checks) == {"env", "image", "log"}, "Missing container canary checks")
    for name, check in checks.items():
        _require(isinstance(check, dict) and set(check) == {"checked", "found"}
                 and type(check["checked"]) is int and 0 < check["checked"] <= 132 and check["found"] is False,
                 f"Incomplete or positive container canary check for {name}")
    _require(checks["env"]["checked"] == 2 and checks["log"]["checked"] == 1, "Incomplete native canary coverage")
    return checks


def observe_container(runtime, canary):
    """Observe the running owned container before the watchdog removes its tmpfs."""
    marker_sha256 = _marker_digest(canary)
    _require(runtime.profile.image_id == IMAGE_ID, "Canary diagnostic requires the fixed a7 image")
    container_id = runtime.start()
    _require(_hash(container_id), "Canary diagnostic requires a verified full container ID")
    digest_arg = repr(marker_sha256).encode("ascii")
    data = _NATIVE + (b"\ntry:\n    print(json.dumps(check(" + digest_arg + b")))"
                      b"\nexcept Exception:\n    raise SystemExit(1) from None\n")
    native = None

    def validate(result):
        nonlocal native
        _require(result.returncode == 0 and not result.stderr and 0 < len(result.stdout) <= 4096,
                 "Invalid container canary response")
        value = _document(result.stdout)
        _native_checks(value, marker_sha256)
        native = value

    result = runtime.cli.run(("exec", "-i", container_id, CONTAINER_PYTHON, "-I", "-B", "-"), input_data=data,
                             deadline=min(runtime.deadline, monotonic() + 5), validate_output=validate, retain_payload=False)
    _require(result.error is None and result.returncode == 0 and native is not None, "Container canary check did not verify")
    return native


def _plain_file(path, limit):
    with _regular_file(path, limit) as (source, size):
        data = source.read(size + 1)
    _require(len(data) == size, "Canary input changed during read")
    return data


def _clean(data, canary):
    _require(canary not in data, "Synthetic credential marker appeared in a checked surface")


def _clean_archive(path, canary):
    with _regular_file(path, MAX_ARCHIVE_BYTES) as (source, size):
        tail = b""
        remaining = size
        while remaining:
            chunk = source.read(min(64 * 1024, remaining))
            _require(chunk, "Source archive changed during canary read")
            remaining -= len(chunk)
            block = tail + chunk
            _clean(block, canary)
            tail = block[1 - len(canary):]
        _require(not source.read(1), "Source archive changed during canary read")


def _build_checks(canary, build_manifest_sha256):
    _require(verify_build_context(CONTEXT) == build_manifest_sha256, "Canary build context differs from the a7 release")
    raw = _plain_file(CONTEXT / "context-manifest.json", _MANIFEST_MAX)
    _require(sha256(raw).hexdigest() == build_manifest_sha256, "Build manifest changed during canary check")
    _clean(raw, canary)
    _clean_archive(CONTEXT / "backend.tar", canary)
    items = _document(raw)["files"]
    for item in items:
        payload = _plain_file(CONTEXT / item["path"], _MIB)
        _require(len(payload) == item["bytes"] and sha256(payload).hexdigest() == item["sha256"],
                 "Build payload changed during canary check")
        _clean(payload, canary)
    return len(items) + 2, sum(item["path"] != "Dockerfile" for item in items) + 5


def _entries(directory, max_entries):
    _require(directory.resolve(strict=True) == directory and not directory.is_symlink(),
             "Canary evidence directory is outside the owned scope")
    entries = list(islice(directory.iterdir(), max_entries + 1))
    _require(len(entries) <= max_entries, "Too many files in owned canary evidence")
    return entries


def _check_provider_cache(path, canary):
    from adapters.executors.deerflow.provider_broker import _CACHE_VERSION, _MAX_BODY, _MAX_CACHE, _usage

    raw = _plain_file(path, _MAX_CACHE)
    _clean(raw, canary)
    cache = _document(raw)
    expected = {"version", "binding_sha256", "receipt_id", "status", "http_status", "usage"}
    status = cache.get("status")
    if status == "SUCCEEDED":
        expected |= {"body_sha256", "body_base64"}
    _require(set(cache) == expected and cache["version"] == _CACHE_VERSION and status in ("SUCCEEDED", "FAILED")
             and _hash(cache["binding_sha256"]) and isinstance(cache["receipt_id"], str)
             and re.fullmatch(_IDENTIFIER, cache["receipt_id"]) is not None
             and type(cache["http_status"]) is int and 100 <= cache["http_status"] <= 599
             and _usage(cache["usage"]) is not None and _usage(cache["usage"]) == cache["usage"],
             "Invalid synthetic Broker cache")
    if status == "SUCCEEDED":
        encoded = cache["body_base64"]
        _require(cache["http_status"] == 200 and _hash(cache["body_sha256"]) and isinstance(encoded, str)
                 and 0 < len(encoded) <= 4 * ((_MAX_BODY + 2) // 3), "Invalid cached response envelope")
        body = b64decode(encoded, validate=True)
        _require(len(body) <= _MAX_BODY and sha256(body).hexdigest() == cache["body_sha256"],
                 "Invalid cached response digest or size")
        _clean(body, canary)


def _check_cli_result(result, reserved, settled, canary):
    _require(set(reserved) == {"output_bytes", "input_bytes"} and set(settled) == {"output_bytes"},
             "Invalid Docker reservation or settlement fields")
    capacity, charged_input, used = reserved["output_bytes"], reserved["input_bytes"], settled["output_bytes"]
    _require(type(capacity) is int and capacity > 0 and type(charged_input) is int and charged_input >= 0
             and type(used) is int and 0 <= used <= capacity, "Invalid Docker reservation or settlement amounts")
    _require(result.keys() - {"stdout_base64", "stderr_base64"} == _CLI_RESULT_FIELDS,
             "Incomplete Docker command result")
    argv, returncode, error = result["argv"], result["returncode"], result["error"]
    stdin_size, stdin_sha256 = result["stdin_bytes"], result["stdin_sha256"]
    _require(isinstance(argv, list) and argv and all(isinstance(arg, str) for arg in argv)
             and (type(returncode) is int or (returncode is None and isinstance(error, str)))
             and (error is None or isinstance(error, str)) and type(stdin_size) is int and stdin_size == charged_input
             and (_hash(stdin_sha256) if stdin_size else stdin_sha256 in (None, _EMPTY_SHA256)),
             "Invalid Docker command metadata")
    output_bytes = 0
    for stream in ("stdout", "stderr"):
        size, digest = result[f"{stream}_bytes"], result[f"{stream}_sha256"]
        _require(type(size) is int and 0 <= size <= capacity and _hash(digest)
                 and (size > 0 or digest == _EMPTY_SHA256), "Invalid Docker stream metadata")
        output_bytes += size
        key = f"{stream}_base64"
        if key in result:
            encoded = result[key]
            _require(isinstance(encoded, str) and len(encoded) == 4 * ((size + 2) // 3),
                     "Invalid retained Docker stream size")
            raw = b64decode(encoded, validate=True)
            _require(len(raw) == size and sha256(raw).hexdigest() == digest, "Retained Docker stream differs from its digest")
            _clean(raw, canary)
    # Invocation failures charge the original reservation. Output-validation failures charge captured bytes.
    _require(output_bytes <= capacity and (used == output_bytes or (error is not None and used == capacity)),
             "Docker result disagrees with settled output usage")


def _check_cli_logs(directory, canary):
    from adapters.executors.deerflow.container_runtime import ContainerRuntimeError, DockerCLI

    groups = {}
    for path in _entries(directory, 2048):
        match = _CLI_RECORD.fullmatch(path.name)
        if match:
            base, kind = match.groups()
            groups.setdefault(base, {})[kind] = path
        else:
            _require(not path.name.startswith(("business-", "cleanup-", ".pending-")), "Unrecognized Docker ledger record")
    _require(groups and all(group.keys() == {"reserved", "result", "usage"} for group in groups.values()),
             "Docker log evidence is missing a reservation, result or settlement")
    # The CLI's 32 MiB total captures raw streams. Retained base64 and metadata use a separate bounded read envelope.
    remaining = 48 * _MIB
    for group in groups.values():
        raw = _plain_file(group["result"], min(33 * _MIB, remaining))
        remaining -= len(raw)
        reservation = _plain_file(group["reserved"], 1024)
        usage = _plain_file(group["usage"], 1024)
        for record in (raw, reservation, usage):
            _clean(record, canary)
        _check_cli_result(_document(raw), _document(reservation), _document(usage), canary)
    _clean(_plain_file(directory / "budget.json", 1024), canary)
    try:
        ledger = DockerCLI.reopen(directory.parent)
        for cleanup in (False, True):
            output_left, input_left = ledger._remaining_budget(cleanup)
            _require(output_left >= 0 and input_left >= 0, "Docker log evidence exceeded its original budget")
    except ContainerRuntimeError:
        raise ValueError("Docker log evidence disagrees with the original budget") from None
    return len(groups)


def _host_checks(directory, canary):
    directory = Path(directory).absolute()
    _require(directory.parent == EVIDENCE and directory != CONTEXT, "Canary evidence is outside this probe")
    entries = {path.name: path for path in _entries(directory, 64)}
    _require({"artifacts", "docker-cli", "kernel-result.json"} <= entries.keys(), "Missing owned canary output evidence")
    artifacts = _entries(entries["artifacts"], 8)
    _require(artifacts, "Missing owned canary artifacts")
    for path in artifacts:
        _require(re.fullmatch(_IDENTIFIER + r"\.(?:json|txt)", path.name), "Unexpected canary artifact name")
        _clean(_plain_file(path, 65536), canary)
    records = _HOST_RECORDS & entries.keys()
    for name in records:
        _clean(_plain_file(entries[name], _MIB), canary)
    cached = []
    if "provider-broker" in entries:
        cached = [path for path in _entries(entries["provider-broker"], 8) if path.name != "writer.lock"]
    for path in cached:
        _require(re.fullmatch(_IDENTIFIER + r"\.json", path.name), "Unexpected synthetic Broker cache file")
        _check_provider_cache(path, canary)

    return _check_cli_logs(entries["docker-cli"], canary), len(artifacts) + len(records) + len(cached)


def verify_canary(canary, native, evidence_dir, *, build_manifest_sha256):
    """Combine native checks with the fixed build inputs and owned output evidence."""
    marker_sha256 = _marker_digest(canary)
    native_checks = _native_checks(native, marker_sha256)
    _require(native["manifest_sha256"] == build_manifest_sha256, "Container canary evidence belongs to a different build")
    try:
        context_count, image_count = _build_checks(canary, build_manifest_sha256)
        _require(native_checks["image"]["checked"] == image_count, "Incomplete baked image canary coverage")
        log_count, output_count = _host_checks(evidence_dir, canary)
    except OSError:
        raise ValueError("A required canary surface could not be read") from None
    counts = {"env": native_checks["env"]["checked"], "context": context_count, "log": log_count + 1,
              "output": output_count, "image": image_count}
    return {"status": "PASSED", "canary_sha256": marker_sha256, "manifest_sha256": build_manifest_sha256,
            "checks": {name: {"checked": count, "found": False} for name, count in counts.items()}}
