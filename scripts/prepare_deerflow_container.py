"""Validate the fixed DeerFlow source archive before sending a Docker build context."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile


COMMIT = "ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4"
ROOT = Path(__file__).resolve().parents[1]
# Exported by the approved git archive command; see docker-l2-source-export-20261124-a1.json.
PINNED_ARCHIVE_SHA256 = "232c3940f68106a480af61b2963925c26c28f2b385d8318b345543d806b4d1ae"
PINNED_ARCHIVE_PATH = "evidence/v2/kernel/deerflow-l2-source-ec3f3d4-20261124-a1.tar"
RUNTIME_FILES = (
    "adapters/executors/deerflow/container_profile.py",
    "adapters/executors/deerflow/container_checkpoint.py",
    "adapters/executors/deerflow/container_checkpoint_io.py",
    "adapters/executors/deerflow/container_checkpoint_native.py",
    "adapters/executors/deerflow/container_continuation.py",
    "adapters/executors/deerflow/container_broker.py",
    "adapters/executors/deerflow/broker_model.py",
    "adapters/executors/deerflow/report_native.py",
    "adapters/executors/deerflow/dedicated_gateway.py",
    "adapters/executors/deerflow/lifecycle_observer.py",
    "adapters/executors/deerflow/output_writer.py",
    "adapters/executors/deerflow/approved_files.py",
    "adapters/executors/deerflow/validation_tool.py",
    "packages/contracts/deerflow.py", "packages/contracts/deerflow_context.py",
    "packages/contracts/deerflow_inference.py", "packages/contracts/deerflow_report.py",
    "packages/contracts/secrets.py", "packages/contracts/enums.py",
    "packages/contracts/v2.py", "packages/contracts/schemas.py",
    "scripts/deerflow_business_fixture.py", "scripts/deerflow_writer_fixture.py",
    "scripts/deerflow_scoped_fixture.py",
    "scripts/deerflow_container_entry.py",
    "deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json",
)
SCHEMA_ASSET = "deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json"
SCHEMA_SHA256 = "eae7eeb5adb3bf62637bccd67f86601130c93d6bfa3d7c77ca28c275e307ca29"
ROOT_FILES = {"backend/pyproject.toml", "backend/uv.lock", "backend/README.md"}
SOURCE_DIRS = ("backend/app/", "backend/packages/harness/", "backend/packages/extension-api/")
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_SOURCE_BYTES = 64 * 1024 * 1024


def validate_source_archive(path: Path, expected_sha256: str) -> dict:
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("invalid source archive size or type")
    if not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise ValueError("invalid source archive hash")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected_sha256:
            raise ValueError("source archive hash mismatch")
        stream.seek(0)
        names, files, total = set(), 0, 0
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for member in archive:
                name = member.name.rstrip("/")
                parts = PurePosixPath(name).parts
                if (not name or name.startswith("/") or "\\" in name or ".." in parts
                        or str(PurePosixPath(name)) != name
                        or any(p in (".git", ".venv", "__pycache__") or p.startswith(".env") for p in parts)):
                    raise ValueError("unsafe source archive path")
                if name in names:
                    raise ValueError("duplicate source archive member")
                names.add(name)
                if member.isdir():
                    if not any(root.startswith(name + "/") or name.startswith(root) for root in SOURCE_DIRS):
                        raise ValueError("source directory outside allowlist")
                    continue
                if not member.isfile() or member.sparse is not None:
                    raise ValueError("source archive contains a special file")
                if name not in ROOT_FILES and not name.startswith(SOURCE_DIRS):
                    raise ValueError("source file outside allowlist")
                files += 1
                total += member.size
                if member.size < 0 or member.size > 8 * 1024 * 1024 or total > MAX_SOURCE_BYTES:
                    raise ValueError("source archive content too large")
        if not ROOT_FILES.issubset(names) or not files:
            raise ValueError("source archive is incomplete")
    return {"sha256": actual, "files": files, "source_bytes": total}


def stage_context(source: Path, expected_sha256: str, destination: Path) -> dict:
    """Create a new allowlisted snapshot; never use the project as Docker's context."""
    source = Path(source)
    destination = Path(destination)
    root = ROOT.resolve()
    pinned = (ROOT / PINNED_ARCHIVE_PATH).resolve()
    if (source.is_symlink() or source.resolve() != pinned or not pinned.is_relative_to(root)):
        raise ValueError("source path is not the managed archive")
    if expected_sha256 != PINNED_ARCHIVE_SHA256:
        raise ValueError("source does not match the independently pinned archive")
    if not destination.resolve().is_relative_to(root) or destination.resolve() == root:
        raise ValueError("build context must be inside this project")
    if destination.exists():
        raise FileExistsError(destination)
    receipt = validate_source_archive(source, expected_sha256)
    staging = Path(tempfile.mkdtemp(prefix=destination.name + ".pending-", dir=destination.parent))
    try:
        copied = staging / "backend.tar"
        with source.open("rb") as incoming, copied.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing)
        validate_source_archive(copied, expected_sha256)
        paths = [ROOT / "deploy/deerflow-l2/Dockerfile"]
        paths.extend(ROOT / name for name in RUNTIME_FILES)
        files = []
        (staging / "payload").mkdir()
        for path in paths:
            if not path.is_file():
                raise ValueError("required build source file is missing")
            if path.is_symlink() or not path.resolve().is_relative_to(root) or path.stat().st_size > 1024 * 1024:
                raise ValueError("invalid build source file")
            relative = path.relative_to(ROOT)
            target = staging / ("Dockerfile" if path.name == "Dockerfile" else Path("payload") / relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()
            if relative.as_posix() == SCHEMA_ASSET and hashlib.sha256(data).hexdigest() != SCHEMA_SHA256:
                raise ValueError("checkpoint schema differs from the independently captured fixed source")
            with target.open("xb") as output:
                output.write(data)
            files.append({"path": target.relative_to(staging).as_posix(),
                          "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {"review_note": "未经人工抽验", "source": {**receipt, "commit": COMMIT}, "files": files}
        with (staging / "context-manifest.json").open("x", encoding="utf8") as output:
            json.dump(manifest, output, ensure_ascii=False, indent=2)
        staging.rename(destination)
    finally:
        if staging.exists():
            if staging.is_symlink() or not staging.resolve().is_relative_to(root):
                raise ValueError("refusing cleanup outside the owned staging directory")
            shutil.rmtree(staging)
    return manifest


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(json.dumps(stage_context(args.archive, args.sha256, args.destination), ensure_ascii=False))
