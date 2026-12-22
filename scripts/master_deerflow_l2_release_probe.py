"""Attest the fixed candidate image's build and model metadata without running a model."""

from contextlib import contextmanager
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import site
import stat
import sys
from time import monotonic, time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.container_watchdog import HOST_PYTHON
from scripts.prepare_deerflow_container import COMMIT, MAX_ARCHIVE_BYTES, PINNED_ARCHIVE_SHA256


IMAGE_ID = "sha256:214e701986c4c6918034e8e7925a64781ee5d1f29c6f58cdb14300e20683d61e"
EVIDENCE = ROOT / "evidence/v2/kernel"
CONTEXT = EVIDENCE / "deerflow-l2-build-context-20261124-a7"
SITE_PACKAGES = ROOT / ".venv/Lib/site-packages"
CONTAINER_PYTHON = "/opt/backend/.venv/bin/python"
IMAGE_FORMAT = '{"Id":{{json .Id}},"Os":{{json .Os}},"Architecture":{{json .Architecture}},"Env":{{json .Config.Env}}}'
MAX_RESPONSE = 8192
HASH = re.compile("[a-f0-9]{64}")
CONFIGS = {
    "regional-sales-fixture": ("offline-regional-sales", "scripts.deerflow_writer_fixture:RegionalSalesModel"),
    "checkpoint-sales-fixture": ("offline-checkpoint-sales", "scripts.deerflow_writer_fixture:CheckpointSalesModel"),
    "text-broker": ("deepseek-v4-pro", "adapters.executors.deerflow.broker_model:BrokerChatModel"),
}
IMPORTS = [
    "adapters.executors.deerflow.container_checkpoint",
    "adapters.executors.deerflow.container_checkpoint_io",
    "adapters.executors.deerflow.container_checkpoint_native",
    "adapters.executors.deerflow.container_continuation",
    "adapters.executors.deerflow.broker_model",
]


_METADATA = br"""
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys

sys.path[:0] = ["/opt/ceo", "/opt/backend"]
os.environ.update(PYTHON_DOTENV_DISABLED="1", LANGSMITH_TRACING="false",
                  OTEL_SDK_DISABLED="true", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")

from deerflow.config.app_config import AppConfig
from deerflow.models.factory import create_chat_model
from scripts.deerflow_container_entry import MODES, _reject_constant, _unique_fields, config_path, gateway_config
from packages.contracts.deerflow_inference import inference_policy_sha256

imports = [
    "adapters.executors.deerflow.container_checkpoint",
    "adapters.executors.deerflow.container_checkpoint_io",
    "adapters.executors.deerflow.container_checkpoint_native",
    "adapters.executors.deerflow.container_continuation",
    "adapters.executors.deerflow.broker_model",
]
for name in imports:
    import_module(name)
from adapters.executors.deerflow.broker_model import BrokerChatModel

def read(path):
    with path.open("rb") as source:
        raw = source.read(256 * 1024 + 1)
    if not 0 < len(raw) <= 256 * 1024:
        raise ValueError("Invalid fixed metadata input size")
    return raw

modes = ("regional-sales-fixture", "checkpoint-sales-fixture", "text-broker")
if set(MODES) != set(modes):
    raise ValueError("Invalid baked Gateway modes")
configs = {}
for mode in modes:
    raw = read(config_path(mode))
    document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    if document != gateway_config(mode=mode):
        raise ValueError("Baked configuration differs from its fixed mode")
    name, implementation = MODES[mode]
    config = AppConfig.model_validate(document)
    model_config = config.get_model_config(name)
    if model_config is None or model_config.model != name or model_config.use != implementation:
        raise ValueError("Official model profile differs from its configured mode")
    instance = create_chat_model(name, app_config=config, attach_tracing=False)
    cls = type(instance)
    if mode == "text-broker" and cls is not BrokerChatModel:
        raise ValueError("Broker mode resolved outside its fixed model")
    configs[mode] = {"model": name, "implementation": implementation,
                     "instance_type": cls.__module__ + ":" + cls.__qualname__, "sha256": sha256(raw).hexdigest()}

print(json.dumps({
    "context_manifest_sha256": sha256(read(Path("/opt/ceo/context-manifest.json"))).hexdigest(),
    "tool_versions": {"python": ".".join(map(str, sys.version_info[:3])), "deerflow_harness": version("deerflow-harness"),
                      "deerflow_extension_api": version("deerflow-extension-api"), "uvicorn": version("uvicorn")},
    "configs": configs, "imports": imports, "egress_policy_sha256": inference_policy_sha256(),
}, separators=(",", ":")), flush=True)
"""


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def _unique_fields(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "Duplicate release metadata field")
    return result


def _reject_constant(_):
    raise ValueError("Invalid release metadata number")


def _document(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    _require(isinstance(value, dict), "Expected a release metadata object")
    return value


@contextmanager
def _regular_file(path, limit):
    _require(path.resolve(strict=True) == path and not path.is_symlink(), "Release file escapes its fixed context")
    before = path.stat()
    _require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= limit, "Invalid release file type or size")
    with path.open("rb") as source:
        current = os.fstat(source.fileno())
        _require((current.st_dev, current.st_ino, current.st_size) == (before.st_dev, before.st_ino, before.st_size),
                 "Release file changed during open")
        yield source, current.st_size


def verify_build_context(context: Path) -> str:
    """Verify the fixed archive and the staged file list, returning the raw manifest hash."""
    context = Path(context).absolute()
    _require(context.is_dir() and context.resolve() == context, "Invalid build context directory")
    with _regular_file(context / "context-manifest.json", 256 * 1024) as (source, size):
        raw = source.read(size + 1)
    _require(len(raw) == size, "Build manifest changed during read")
    manifest = _document(raw)
    source = manifest.get("source")
    _require(set(manifest) == {"source", "files", "review_note"} and manifest["review_note"] == "未经人工抽验"
             and isinstance(source, dict) and set(source) == {"commit", "sha256", "files", "source_bytes"}
             and source["commit"] == COMMIT and source["sha256"] == PINNED_ARCHIVE_SHA256
             and all(type(source[field]) is int and source[field] > 0 for field in ("files", "source_bytes")),
             "Build manifest differs from the fixed DeerFlow source")
    with _regular_file(context / "backend.tar", MAX_ARCHIVE_BYTES) as (archive, _):
        _require(file_digest(archive, "sha256").hexdigest() == PINNED_ARCHIVE_SHA256, "Build source archive hash differs")

    files = manifest["files"]
    _require(isinstance(files, list) and 1 <= len(files) <= 128, "Invalid build payload list")
    seen = set()
    for item in files:
        _require(isinstance(item, dict) and set(item) == {"path", "bytes", "sha256"}, "Invalid build payload record")
        name, size, digest = item["path"], item["bytes"], item["sha256"]
        _require(isinstance(name, str) and type(size) is int and 0 < size <= 1024 * 1024 and _hash(digest),
                 "Invalid build payload identity")
        parts = PurePosixPath(name).parts
        _require(name == "Dockerfile" or (len(parts) >= 2 and parts[0] == "payload"
                 and "/".join(parts) == name and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) for part in parts)),
                 "Invalid build payload path")
        _require(name.casefold() not in seen, "Duplicate build payload path")
        seen.add(name.casefold())
        with _regular_file(context.joinpath(*parts), size) as (payload, actual):
            _require(actual == size and file_digest(payload, "sha256").hexdigest() == digest,
                     "Build payload length or hash differs")
    _require("dockerfile" in seen and any(path.startswith("payload/") for path in seen), "Build context is incomplete")
    actual_files = set()
    for path in context.rglob("*"):
        _require(not path.is_symlink() and path.resolve(strict=True) == path, "Build context contains a linked entry")
        if not path.is_dir():
            actual_files.add(path.relative_to(context).as_posix().casefold())
    _require(actual_files == seen | {"context-manifest.json", "backend.tar"}, "Build context contains unlisted files")
    return sha256(raw).hexdigest()


def _execution_manifest(profile, build_manifest_sha256, metadata):
    from packages.contracts.deerflow_inference import inference_policy_sha256
    from packages.contracts.v2 import DeerFlowExecutionManifest

    _require(profile.image_id == IMAGE_ID and _hash(build_manifest_sha256), "Invalid fixed image or build digest")
    _require(isinstance(metadata, dict) and set(metadata) == {
        "context_manifest_sha256", "tool_versions", "configs", "imports", "egress_policy_sha256",
    } and metadata["context_manifest_sha256"] == build_manifest_sha256 and metadata["imports"] == IMPORTS
        and metadata["egress_policy_sha256"] == inference_policy_sha256(), "Native release metadata does not match the fixed build")
    configs = metadata["configs"]
    _require(isinstance(configs, dict) and set(configs) == set(CONFIGS), "Native metadata does not cover all baked modes")
    for mode, (model, implementation) in CONFIGS.items():
        row = configs[mode]
        _require(isinstance(row, dict) and set(row) == {"model", "implementation", "instance_type", "sha256"}
                 and row["model"] == model and row["implementation"] == row["instance_type"] == implementation
                 and _hash(row["sha256"]), "Wrong model in native baked-mode metadata")
    return DeerFlowExecutionManifest.model_validate({
        "image_id": profile.image_id, "deerflow_commit": COMMIT, "profile_version": "deerflow-container-v1",
        "profile_template_sha256": profile.template_sha256(), "build_manifest_sha256": build_manifest_sha256,
        "tool_versions": metadata["tool_versions"], "egress_policy_sha256": metadata["egress_policy_sha256"],
    }).model_dump(mode="json")


def release_evidence(profile, container_id, build_manifest_sha256, metadata, cleanup, *,
                     independent_absence, watchdog_exit_code):
    manifest = _execution_manifest(profile, build_manifest_sha256, metadata)
    _require(_hash(container_id) and isinstance(cleanup, dict) and cleanup.get("status") == "VERIFIED"
             and cleanup.get("reason") == "success" and cleanup.get("attempt_id") == profile.attempt_id
             and cleanup.get("instance_id") == profile.instance_id and cleanup.get("container_id") == container_id
             and cleanup.get("container_absent") is True and cleanup.get("absent_by_deadline") is True
             and cleanup.get("process_cleanup_status") == "CLEANED" and cleanup.get("monitor_error_type") is None
             and "cleanup_error_type" not in cleanup and _hash(cleanup.get("arm_id"))
             and independent_absence is True and type(watchdog_exit_code) is int and watchdog_exit_code == 0,
             "Release publication requires verified owned cleanup and a clean watchdog exit")
    return {"status": "VERIFIED", "scope": "fixed_image_metadata", "execution_manifest": manifest, "image_id": IMAGE_ID,
            "attempt_id": profile.attempt_id, "instance_id": profile.instance_id, "container_id": container_id,
            "native_metadata": metadata, "cleanup": cleanup, "independent_absence": "FULL_ID_VERIFIED",
            "watchdog_exit_code": 0, "external_provider_requests": 0, "review_note": "未经人工抽验"}


def _image_profile(cli, attempt_id, instance_id, deadline):
    from adapters.executors.deerflow.container_profile import ContainerProfile

    profile = None

    def validate(result):
        nonlocal profile
        value = _document(result.stdout)
        _require(result.returncode == 0 and set(value) == {"Id", "Os", "Architecture", "Env"}
                 and value["Id"] == IMAGE_ID and value["Os"] == "linux" and value["Architecture"] == "amd64"
                 and isinstance(value["Env"], list), "Fixed Docker image inspect did not match Linux amd64")
        profile = ContainerProfile(IMAGE_ID, attempt_id, instance_id, image_env=tuple(value["Env"]))

    result = cli.run(("image", "inspect", IMAGE_ID, "--format", IMAGE_FORMAT), deadline=deadline,
                     validate_output=validate, retain_payload=False)
    _require(result.error is None and result.returncode == 0 and profile is not None, "Fixed Docker image did not verify")
    return profile


def _native_metadata(runtime, container_id, build_manifest_sha256):
    metadata = None
    _require(runtime.start() == container_id, "Fixed metadata exec belongs to a foreign container")

    def validate(result):
        nonlocal metadata
        _require(result.returncode == 0 and 0 < len(result.stdout) <= MAX_RESPONSE, "Invalid native metadata response size")
        value = _document(result.stdout)
        _execution_manifest(runtime.profile, build_manifest_sha256, value)
        metadata = value

    result = runtime.cli.run(("exec", "-i", container_id, CONTAINER_PYTHON, "-I", "-B", "-"), input_data=_METADATA,
                             deadline=min(runtime.deadline, monotonic() + 5), validate_output=validate, retain_payload=False)
    _require(result.error is None and result.returncode == 0 and metadata is not None, "Fixed native metadata exec did not verify")
    return metadata


def _save(directory, name, value):
    with (directory / name).open("xb") as output:
        output.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def run_probe(name):
    _require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
             "Use the verified direct Python 3.12.14 base interpreter")
    _require(SITE_PACKAGES.is_dir(), "Project site-packages directory unavailable")
    site.addsitedir(str(SITE_PACKAGES))
    from adapters.executors.deerflow import container_watchdog as watch
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI, _quota_lock
    from scripts.master_deerflow_container_probe import verify_absence

    _require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name) is not None,
             "Expected a new evidence directory name")
    _require(EVIDENCE.is_dir() and EVIDENCE.resolve() == EVIDENCE, "Evidence root must stay inside the project")
    directory = EVIDENCE / name
    directory.mkdir(mode=0o700, exist_ok=False)
    deadline, deadline_utc = monotonic() + 90, time() + 90
    attempt_id, instance_id = str(uuid4()), str(uuid4())
    summary = {"status": "FAILED", "scope": "fixed_image_metadata", "image_id": IMAGE_ID, "attempt_id": attempt_id,
               "instance_id": instance_id, "review_note": "未经人工抽验", "external_provider_requests": 0}
    errors = []
    runtime = container_id = process = receipt = metadata = exit_code = None
    independent_absence = False
    phase = "verify-build-context"
    try:
        build_sha256 = verify_build_context(CONTEXT)
        summary["build_manifest_sha256"] = build_sha256
        phase = "inspect-image"
        cli = DockerCLI(directory, timeout=5, per_call_output_limit=MAX_RESPONSE, total_output_limit=128 * 1024)
        profile = _image_profile(cli, attempt_id, instance_id, deadline)
        runtime = ContainerRuntime(profile, directory, cli, deadline=deadline, deadline_utc=deadline_utc)
        phase = "create"
        container_id = runtime.create()
        summary["container_id"] = container_id
        phase = "arm-watchdog"
        try:
            process = watch.arm(runtime, container_id)
        except watch.WatchdogArmError as error:
            process, receipt = error.process, error.receipt
            raise
        phase = "read-native-metadata"
        metadata = _native_metadata(runtime, container_id, build_sha256)
        _save(directory, "native-metadata.json", metadata)
    except Exception as error:
        errors.append({"phase": phase, "error_type": type(error).__name__, "message": str(error)})
    finally:
        if runtime is not None:
            if process is not None:
                try:
                    receipt = watch.request_cleanup(runtime, container_id, "error" if errors else "success", timeout=40)
                except Exception as error:
                    errors.append({"phase": "watchdog-cleanup", "error_type": type(error).__name__, "message": str(error)})
                try:
                    exit_code = process.wait(timeout=40)
                except Exception as error:
                    errors.append({"phase": "watchdog-exit", "error_type": type(error).__name__, "message": str(error)})
            if process is None or (exit_code is not None and (not receipt or receipt.get("status") != "VERIFIED")):
                try:
                    with _quota_lock(directory / "watchdog.lock"):
                        runtime.cleanup()
                except Exception as error:
                    errors.append({"phase": "owned-cleanup", "error_type": type(error).__name__, "message": str(error)})
            try:
                container_id = container_id or runtime._known_id()
                _require(_hash(container_id), "Docker creation outcome lacks a verified full ID")
                verify_absence(runtime.cli, container_id)
                independent_absence = True
            except Exception as error:
                errors.append({"phase": "independent-absence", "error_type": type(error).__name__, "message": str(error)})
    if not errors:
        try:
            summary = release_evidence(profile, container_id, build_sha256, metadata, receipt,
                                       independent_absence=independent_absence, watchdog_exit_code=exit_code)
        except ValueError as error:
            errors.append({"phase": "release-verdict", "error_type": type(error).__name__, "message": str(error)})
    if errors:
        summary.update(errors=errors, cleanup=receipt, watchdog_exit_code=exit_code,
                       independent_absence="FULL_ID_VERIFIED" if independent_absence else "UNVERIFIED")
    _save(directory, "release-metadata.json", summary)
    return summary


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Expected one new evidence directory name")
    result = run_probe(sys.argv[1])
    print(json.dumps({"status": result["status"], "image_id": IMAGE_ID, "review_note": "未经人工抽验"}, ensure_ascii=False))
    raise SystemExit(0 if result["status"] == "VERIFIED" else 1)
