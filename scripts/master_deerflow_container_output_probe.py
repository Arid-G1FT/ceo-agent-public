"""Measure the default combined Docker CLI output budget on the pinned image."""

from hashlib import sha256
import json
from pathlib import Path
import re
import site
import sys
from time import monotonic, time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.master_deerflow_l2_release_probe import (
    CONTAINER_PYTHON, EVIDENCE, HOST_PYTHON, IMAGE_ID, SITE_PACKAGES, _document, _image_profile, _regular_file,
)


MIB = 1024 * 1024
STREAM_BYTES = 4 * MIB
FRAME_BYTES = 2 * STREAM_BYTES
CALL_CAP = 24 * MIB
TOTAL_CAP = 32 * MIB
INPUT_CAP = 8 * MIB
_RESULT_KEYS = {"argv", "returncode", "error", "stdin_bytes", "stdin_sha256", "stdout_bytes", "stdout_sha256",
                "stderr_bytes", "stderr_sha256"}
_BUSINESS_FILE = re.compile(r"(business-[0-9a-f]{32})\.(reserved|result|usage)\.json")
_HASH = re.compile(r"[a-f0-9]{64}")
_FRAME = b"""import sys

for pipe, byte in ((sys.stdout.buffer, b"O"), (sys.stderr.buffer, b"E")):
    block = byte * 65536
    for _ in range(64):
        pipe.write(block)
    pipe.flush()
"""


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _digest(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _settled_output(result, reservation, usage):
    _require(isinstance(reservation, dict) and set(reservation) == {"output_bytes", "input_bytes"}
             and type(reservation["output_bytes"]) is int and 0 < reservation["output_bytes"] <= CALL_CAP
             and type(reservation["input_bytes"]) is int and 0 <= reservation["input_bytes"] <= 256 * 1024,
             "Invalid output reservation")
    _require(isinstance(result, dict) and _RESULT_KEYS <= result.keys() <= _RESULT_KEYS | {"stdout_base64", "stderr_base64"}
             and type(result["returncode"]) is int and type(result["stdin_bytes"]) is int
             and result["stdin_bytes"] == reservation["input_bytes"]
             and (_digest(result["stdin_sha256"]) or (result["stdin_bytes"] == 0 and result["stdin_sha256"] is None))
             and isinstance(result["argv"], list) and len(result["argv"]) >= 4
             and all(isinstance(arg, str) for arg in result["argv"])
             and all(type(result[f"{stream}_bytes"]) is int and result[f"{stream}_bytes"] >= 0
                     and _digest(result[f"{stream}_sha256"]) for stream in ("stdout", "stderr")),
             "Invalid or unconfirmed CLI output result")
    captured = result["stdout_bytes"] + result["stderr_bytes"]
    reserved = reservation["output_bytes"]
    _require((result["error"] is None and result["returncode"] == 0 and captured <= reserved)
             or (result["error"] == "output limit" and captured == reserved),
             "CLI output is neither successful nor a proven output limit")
    _require(isinstance(usage, dict) and set(usage) == {"output_bytes"} and type(usage["output_bytes"]) is int
             and usage["output_bytes"] == captured, "Output usage does not match captured bytes")
    return captured


def verify_frame(result, reservation, usage, *, remaining, argv, stdin):
    """Verify a fixed 4 MiB per-stream frame without retaining either payload."""
    captured = _settled_output(result, reservation, usage)
    _require(type(remaining) is int and 0 < remaining <= TOTAL_CAP and set(result) == _RESULT_KEYS
             and reservation["output_bytes"] == min(CALL_CAP, remaining) and result["argv"] == list(argv)
             and result["stdin_bytes"] == len(stdin) and result["stdin_sha256"] == sha256(stdin).hexdigest(),
             "Output frame differs from its fixed command or reservation")
    _require(captured == min(FRAME_BYTES, remaining)
             and result["error"] == ("output limit" if remaining < FRAME_BYTES else None),
             "Output frame did not reach its expected capture boundary")
    for stream, byte in (("stdout", b"O"), ("stderr", b"E")):
        count = result[f"{stream}_bytes"]
        _require(count <= STREAM_BYTES and result[f"{stream}_sha256"] == sha256(byte * count).hexdigest(),
                 "Captured stream does not match the fixed frame prefix")
    return captured


def _ledger_record(path):
    try:
        with _regular_file(path, 256 * 1024) as (source, size):
            raw = source.read(size + 1)
        _require(len(raw) == size, "Docker output record changed during read")
        return _document(raw)
    except (OSError, RecursionError) as error:
        raise ValueError("Invalid Docker output evidence") from error


def _business_records(directory):
    records = {}
    for file in directory.glob("business-*.json"):
        match = _BUSINESS_FILE.fullmatch(file.name)
        _require(match is not None, "Unexpected business ledger filename")
        base, kind = match.groups()
        records.setdefault(base, {})[kind] = file
    for paths in records.values():
        _require(set(paths) == {"reserved", "result", "usage"}, "Business output lacks a settled command receipt")
    return records


def business_output(directory):
    """Sum only complete, corroborated business results on the output ledger."""
    used = 0
    for paths in _business_records(directory).values():
        used += _settled_output(_ledger_record(paths["result"]), _ledger_record(paths["reserved"]), _ledger_record(paths["usage"]))
    _require(0 <= used <= TOTAL_CAP, "Business output exceeds the default total")
    return used


def _require_default_budget(cli):
    _require((cli.per_call_output_limit, cli.total_output_limit, cli.total_input_limit) == (CALL_CAP, TOTAL_CAP, INPUT_CAP),
             "Docker CLI ledger does not use the original default limits")


def verify_reopened_exhaustion(attempt_root, args, stdin, deadline):
    from adapters.executors.deerflow.container_runtime import ContainerRuntimeError, DockerCLI

    reopened = DockerCLI.reopen(attempt_root, timeout=5)
    _require_default_budget(reopened)
    directory = reopened.directory
    _require(directory == Path(attempt_root).resolve() / "docker-cli" and business_output(directory) == TOTAL_CAP
             and reopened._remaining_budget(False)[0] == 0, "Reopened default business output is not exhausted")
    before = set(directory.glob("business-*"))
    _require(monotonic() < deadline, "Cannot verify output refusal after the deadline")
    try:
        reopened.run(args, input_data=stdin, deadline=deadline, retain_payload=False)
    except ContainerRuntimeError as error:
        _require(str(error) == "Docker output limit exhausted", "Reopened call was denied for the wrong reason")
    else:
        raise ValueError("Reopened exhausted ledger admitted a business call")
    _require(set(directory.glob("business-*")) == before, "Exhausted call created a new business reservation or result")


def _pressure(runtime, container_id, deadline, summary):
    from adapters.executors.deerflow.container_runtime import _DOCKER, _HOST

    cli = runtime.cli
    _require_default_budget(cli)
    args = ("exec", "-i", container_id, CONTAINER_PYTHON, "-I", "-B", "-")
    argv = [_DOCKER, "--host", _HOST, *args]
    setup = business_output(cli.directory)
    _require(0 < setup < STREAM_BYTES, "Setup bytes leave no valid four-frame acceptance window")
    summary["setup_output_bytes"] = setup
    used = setup
    for index in range(1, 5):
        remaining = TOTAL_CAP - used
        before = _business_records(cli.directory)
        command = cli.run(args, input_data=_FRAME, deadline=deadline, retain_payload=False)
        after = _business_records(cli.directory)
        _require(set(before) <= after.keys() and len(after.keys() - before.keys()) == 1,
                 "Frame lacks exactly one new settled CLI record")
        name, = after.keys() - before.keys()
        paths = after[name]
        result, reservation, usage = (_ledger_record(paths[kind]) for kind in ("result", "reserved", "usage"))
        _require((command.returncode, command.error) == (result["returncode"], result["error"]),
                 "Returned CLI status differs from its ledger result")
        captured = verify_frame(result, reservation, usage, remaining=remaining, argv=argv, stdin=_FRAME)
        used += captured
        _require(business_output(cli.directory) == used, "Frame settlement did not match the cumulative ledger")
        summary["frames"].append({"index": index, "ledger_record": name, "remaining_before": remaining,
                                  "reserved_output_bytes": reservation["output_bytes"], "settled_output_bytes": captured,
                                  "stdout_bytes": result["stdout_bytes"], "stdout_sha256": result["stdout_sha256"],
                                  "stderr_bytes": result["stderr_bytes"], "stderr_sha256": result["stderr_sha256"],
                                  "cli_error": command.error, "cli_returncode": command.returncode})
        if command.error == "output limit":
            break
    _require(len(summary["frames"]) == 4 and summary["frames"][-1]["cli_error"] == "output limit"
             and used == TOTAL_CAP, "Default cumulative output boundary was not observed")
    summary["business_output_bytes"] = used
    verify_reopened_exhaustion(runtime.directory, args, _FRAME, deadline)
    summary["reopened_business_refusal"] = "BEFORE_RESERVATION"


def run_probe(name):
    _require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
             "Use the verified direct Python 3.12.14 base interpreter")
    _require(SITE_PACKAGES.is_dir(), "Project site-packages are unavailable")
    site.addsitedir(str(SITE_PACKAGES))
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI
    from scripts.master_deerflow_container_probe import save_json
    from scripts.master_deerflow_container_restore_probe import (
        Generation, _cleanup_generation, _create_and_arm, _require_watchdog_receipt, verified_release,
    )

    _require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name) is not None,
             "Expected a new evidence directory name")
    _require(EVIDENCE.is_dir() and EVIDENCE.resolve() == EVIDENCE, "Evidence root must stay inside the project")
    directory = EVIDENCE / name
    directory.mkdir(mode=0o700, exist_ok=False)
    deadline, deadline_utc = monotonic() + 90, time() + 90
    attempt_id, instance_id = str(uuid4()), str(uuid4())
    summary = {"status": "FAILED", "scope": "default_host_output_quota", "image_id": IMAGE_ID, "attempt_id": attempt_id,
               "instance_id": instance_id, "external_provider_requests": 0, "review_note": "未经人工抽验", "frames": [],
               "per_call_output_configuration_bytes": CALL_CAP, "total_business_output_configuration_bytes": TOTAL_CAP,
               "cleanup": {}}
    generation = None
    phase = "verified-release"
    try:
        release, release_hash = verified_release()
        summary.update(release_metadata_sha256=release_hash, build_manifest_sha256=release["build_manifest_sha256"])
        cli = DockerCLI(directory, timeout=5)
        _require_default_budget(cli)
        phase = "fixed-image-profile"
        profile = _image_profile(cli, attempt_id, instance_id, deadline)
        _require(profile.image_id == IMAGE_ID and profile.template_sha256() == release["profile_template_sha256"],
                 "Fixed image differs from the verified profile template")
        generation = Generation(ContainerRuntime(profile, directory, cli, deadline=deadline, deadline_utc=deadline_utc))
        phase = "create-and-arm"
        _create_and_arm(generation, summary["cleanup"])
        phase = "start-and-measure"
        starting = monotonic()
        _require(generation.runtime.start() == generation.container_id, "Probe start differs from the owned container")
        # The fixed Gateway waits for bootstrap for up to 30 seconds. No business bootstrap is installed.
        _pressure(generation.runtime, generation.container_id, min(generation.runtime.deadline, starting + 26), summary)
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        if generation is not None:
            try:
                _cleanup_generation(generation, "error" if "error" in summary else "success", summary["cleanup"])
                if "error" not in summary:
                    _require_watchdog_receipt(generation.receipt, attempt_id=attempt_id, instance_id=instance_id,
                                              container_id=generation.container_id, reason="success")
                    report = summary["cleanup"]
                    _require(generation.acknowledged and generation.absent and report.get("watchdog_exit_code") == 0
                             and report.get("independent_absence") == "FULL_ID_VERIFIED"
                             and not report.get("local_fallback") and "watchdog_cleanup_error" not in report,
                             "Successful pressure requires independent exact cleanup without fallback")
            except Exception as error:
                summary["cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
    if "error" not in summary and "cleanup_error" not in summary:
        summary["status"] = "PASSED"
    save_json(directory, "summary.json", summary)
    print(json.dumps({key: summary[key] for key in ("status", "scope", "image_id", "review_note")}, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "PASSED" else 1


if __name__ == "__main__":
    try:
        _require(len(sys.argv) == 2, "Expected exactly one new evidence directory name")
        result = run_probe(sys.argv[1])
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        result = 1
    raise SystemExit(result)
