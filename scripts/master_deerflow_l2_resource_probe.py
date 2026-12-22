"""Repeat the six bounded resource probes in the verified L2 release image."""
import json
from pathlib import Path
import re
import site
import sys
from time import monotonic
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from scripts import master_deerflow_container_limits_probe as limits
from scripts.master_deerflow_container_probe import FILES, ready, require, save_json, sha256
from scripts.master_deerflow_container_restore_probe import (
    Generation, _create_and_arm, _cleanup_generation, _require_watchdog_receipt, verified_release,
)
from scripts.master_deerflow_l2_release_probe import HOST_PYTHON, IMAGE_ID, SITE_PACKAGES, _image_profile

EVIDENCE = ROOT / "evidence/v2/kernel"


def verify_measurements(observations):
    require(isinstance(observations, dict) and set(observations) == {name for name, _ in limits._PHASES},
            "All six resource measurements are required")
    for name, code in limits._PHASES:
        row = observations[name]
        require(isinstance(row, dict) and type(row.get("returncode")) is int and row["returncode"] == 0
                and row.get("cli_error") is None
                and row.get("stdin_sha256") == sha256((limits._COMMON + code).encode("utf-8")),
                "Resource measurement differs from the successful fixed payload")
    require(limits._verified_child_oom(observations["memory"]), "The child cgroup OOM remains unconfirmed")


def run_probe(name):
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI

    require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the verified direct Python 3.12.14 base interpreter")
    site.addsitedir(str(SITE_PACKAGES))
    require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name), "Invalid evidence name")
    require(EVIDENCE.is_dir() and EVIDENCE.resolve() == EVIDENCE, "Evidence must remain inside the project")
    directory = EVIDENCE / name
    directory.mkdir(mode=0o700, exist_ok=False)
    summary = {"status": "FAILED", "review_note": "未经人工抽验", "image_id": IMAGE_ID,
               "external_provider_requests": 0, "observations": {}, "cleanup": {},
               "unmeasured": ["kernel_lifecycle", "host_cumulative_output"]}
    generation = None
    phase = "release"
    started = monotonic()
    deadline = started + 360
    try:
        release, release_sha = verified_release()
        summary.update(release_metadata_sha256=release_sha, build_manifest_sha256=release["build_manifest_sha256"])
        cli = DockerCLI(directory, timeout=30)
        attempt, instance, grant = (str(uuid4()) for _ in range(3))
        profile = _image_profile(cli, attempt, instance, deadline)
        require(profile.template_sha256() == release["profile_template_sha256"], "Resource profile differs from release")
        runtime = ContainerRuntime(profile, directory, cli, deadline=deadline)
        generation = Generation(runtime)
        summary.update(attempt_id=attempt, instance_id=instance)
        phase = "create-and-arm"
        _create_and_arm(generation, summary["cleanup"])
        summary["container_id"] = generation.container_id
        phase = "start-and-readiness"
        require(runtime.start() == generation.container_id, "Start changed the owned container")
        runtime.install({"attempt_id": attempt, "instance_id": instance, "container_id": generation.container_id,
                         "grant_id": grant, "prompt_sha256": sha256(b"Fixed resource isolation probe"),
                         "mode": "regional-sales-fixture", "files": FILES})
        business = ContainerRuntime(profile, directory, cli, deadline=runtime.deadline - 40)
        readiness = ContainerRuntime(profile, directory, cli, deadline=min(business.deadline, monotonic() + 30))
        save_json(directory, "readiness.json", ready(readiness))
        for phase, code in limits._PHASES:
            row = limits._probe_phase(business, cli, generation.container_id, phase, code)
            summary["observations"][phase] = row
            save_json(directory, phase + ".json", row)
        memory = summary["observations"]["memory"]
        if memory.get("outcome") in ("not_measured_windows_headroom", "not_measured_vm_headroom"):
            summary["status"] = "PARTIAL"
            summary["unmeasured"].append("container_memory_oom")
        else:
            verify_measurements(summary["observations"])
            summary["status"] = "MEASURED"
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        if generation is not None:
            reason = "success" if summary["status"] == "MEASURED" else "cancel"
            try:
                _cleanup_generation(generation, reason, summary["cleanup"])
                _require_watchdog_receipt(generation.receipt, attempt_id=generation.runtime.profile.attempt_id,
                                          instance_id=generation.runtime.profile.instance_id,
                                          container_id=generation.container_id, reason=reason)
                require(generation.acknowledged and generation.absent
                        and summary["cleanup"].get("watchdog_exit_code") == 0
                        and not summary["cleanup"].get("local_fallback"), "Independent watchdog cleanup required")
                if summary["status"] == "MEASURED":
                    summary["status"] = "RESOURCE_PROBE_PASSED"
            except Exception as error:
                summary["status"] = "FAILED"
                summary["cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
        summary.update(phase=phase, elapsed_seconds=round(monotonic() - started, 3))
        if monotonic() > deadline:
            summary["status"] = "FAILED"
            summary["deadline_exceeded"] = True
        save_json(directory, "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "RESOURCE_PROBE_PASSED" else 1


if __name__ == "__main__":
    require(len(sys.argv) == 2, "Expected one new evidence directory name")
    raise SystemExit(run_probe(sys.argv[1]))
