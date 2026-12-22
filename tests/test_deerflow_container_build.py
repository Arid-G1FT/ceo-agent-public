import hashlib
import io
import tarfile
import ast

import pytest

from scripts.prepare_deerflow_container import validate_source_archive


def archive(path, entries):
    with tarfile.open(path, "w") as output:
        for name, content, kind in entries:
            item = tarfile.TarInfo(name)
            item.type = kind
            item.size = len(content) if kind == tarfile.REGTYPE else 0
            item.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else ""
            output.addfile(item, io.BytesIO(content) if item.size else None)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_pinned_backend_archive_is_read_without_extracting(tmp_path):
    source = tmp_path / "source.tar"
    entries = [(name, b"source", tarfile.REGTYPE) for name in (
        "backend/pyproject.toml", "backend/uv.lock", "backend/README.md",
        "backend/app/gateway/app.py", "backend/packages/harness/pyproject.toml",
        "backend/packages/extension-api/pyproject.toml")]
    digest = archive(source, entries)
    receipt = validate_source_archive(source, digest)
    assert receipt["sha256"] == digest and receipt["files"] == len(entries)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source.tar"]


@pytest.mark.parametrize("name,kind,reason", [
    ("backend/.env", tarfile.REGTYPE, "unsafe"),
    ("backend/.venv/secret.json", tarfile.REGTYPE, "unsafe"),
    ("backend/app/../../outside.py", tarfile.REGTYPE, "unsafe"),
    ("/backend/app/source.py", tarfile.REGTYPE, "unsafe"),
    ("backend/app/link", tarfile.SYMTYPE, "special"),
    ("backend/app/device", tarfile.CHRTYPE, "special"),
    ("backend/app/.env", tarfile.REGTYPE, "unsafe"),
    ("backend/app/__pycache__/module.pyc", tarfile.REGTYPE, "unsafe"),
])
def test_archive_rejects_host_data_paths_and_special_files(tmp_path, name, kind, reason):
    source = tmp_path / "source.tar"
    valid = [(name, b"source", tarfile.REGTYPE) for name in (
        "backend/pyproject.toml", "backend/uv.lock", "backend/README.md")]
    digest = archive(source, valid + [(name, b"untrusted", kind)])
    with pytest.raises(ValueError, match=reason):
        validate_source_archive(source, digest)


def test_archive_hash_and_duplicate_members_fail_closed(tmp_path):
    source = tmp_path / "source.tar"
    entry = ("backend/app/module.py", b"source", tarfile.REGTYPE)
    digest = archive(source, [entry, entry])
    with pytest.raises(ValueError, match="duplicate"):
        validate_source_archive(source, digest)
    with pytest.raises(ValueError, match="hash"):
        validate_source_archive(source, "0" * 64)


def test_context_stages_only_declared_source_and_never_overwrites(tmp_path, monkeypatch):
    import scripts.prepare_deerflow_container as build
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build, "RUNTIME_FILES", ("adapters/executors/deerflow/container_profile.py",))
    source = tmp_path / "evidence/v2/kernel/deerflow-l2-source-ec3f3d4-20261124-a1.tar"
    source.parent.mkdir(parents=True)
    digest = archive(source, [(name, b"source", tarfile.REGTYPE) for name in (
        "backend/pyproject.toml", "backend/uv.lock", "backend/README.md")])
    monkeypatch.setattr(build, "PINNED_ARCHIVE_SHA256", digest)
    template = tmp_path / "deploy/deerflow-l2/Dockerfile"
    template.parent.mkdir(parents=True)
    template.write_text("FROM fixed@sha256:example")
    module = tmp_path / "adapters/executors/deerflow/container_profile.py"
    module.parent.mkdir(parents=True)
    module.write_text("# runtime")
    (module.parent / "unlisted_local_module.py").write_text("# must remain on host")
    (module.parent / ".env").write_text("SYNTHETIC_SECRET_CANARY")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/real-usage-ledger.json").write_text("DO_NOT_COPY")
    destination = tmp_path / "context"
    receipt = build.stage_context(source, digest, destination)
    assert (destination / "payload/adapters/executors/deerflow/container_profile.py").read_text() == "# runtime"
    assert receipt["source"]["sha256"] == digest
    assert not (destination / "payload/data").exists()
    assert not list(destination.rglob(".env"))
    assert not list(destination.rglob("unlisted_local_module.py"))
    with pytest.raises(FileExistsError):
        build.stage_context(source, digest, destination)
    with pytest.raises(ValueError):
        build.stage_context(source, digest, tmp_path.parent / "outside")


def test_self_reported_hash_cannot_claim_the_fixed_commit(tmp_path, monkeypatch):
    import scripts.prepare_deerflow_container as build
    monkeypatch.setattr(build, "ROOT", tmp_path)
    source = tmp_path / "evidence/v2/kernel/deerflow-l2-source-ec3f3d4-20261124-a1.tar"
    source.parent.mkdir(parents=True)
    digest = archive(source, [(name, b"substituted", tarfile.REGTYPE) for name in (
        "backend/pyproject.toml", "backend/uv.lock", "backend/README.md")])
    with pytest.raises(ValueError, match="pinned"):
        build.stage_context(source, digest, tmp_path / "context")
    assert not (tmp_path / "context").exists()


def test_external_archive_rejected_before_content_is_read(tmp_path, monkeypatch):
    import scripts.prepare_deerflow_container as build
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(build, "ROOT", root)
    external = tmp_path / "external.tar"
    external.write_bytes(b"PUBLIC_SYNTHETIC_TEST_FILE")
    def forbidden(*args, **kwargs):
        raise AssertionError("external file contents were read")
    monkeypatch.setattr(build, "validate_source_archive", forbidden)
    with pytest.raises(ValueError, match="source path"):
        build.stage_context(external, "0" * 64, root / "context")


def test_failed_copy_is_not_published_as_a_build_context(tmp_path, monkeypatch):
    import scripts.prepare_deerflow_container as build
    monkeypatch.setattr(build, "ROOT", tmp_path)
    source = tmp_path / "evidence/v2/kernel/deerflow-l2-source-ec3f3d4-20261124-a1.tar"
    source.parent.mkdir(parents=True)
    digest = archive(source, [(name, b"source", tarfile.REGTYPE) for name in (
        "backend/pyproject.toml", "backend/uv.lock", "backend/README.md")])
    monkeypatch.setattr(build, "PINNED_ARCHIVE_SHA256", digest)
    def corrupt_copy(incoming, outgoing):
        outgoing.write(b"truncated")
    monkeypatch.setattr(build.shutil, "copyfileobj", corrupt_copy)
    with pytest.raises(ValueError, match="hash"):
        build.stage_context(source, digest, tmp_path / "context")
    assert not (tmp_path / "context").exists()
    assert not list(tmp_path.glob("context.pending-*"))


def test_runtime_manifest_covers_project_import_dependencies():
    import scripts.prepare_deerflow_container as build
    declared = set(build.RUNTIME_FILES)
    missing = set()
    for name in declared:
        if not name.endswith(".py"):
            continue  # JSON runtime assets have no Python imports to resolve.
        module = name[:-3].replace("/", ".")
        for node in ast.walk(ast.parse((build.ROOT / name).read_text("utf8"))):
            targets = []
            if isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(module.split(".")[:-node.level]) if node.level else ""
                target = ".".join(part for part in (base, node.module) if part)
                targets.extend([target, *(target + "." + alias.name for alias in node.names)])
            for target in targets:
                if target.startswith(("packages.", "adapters.", "scripts.")):
                    relative = target.replace(".", "/") + ".py"
                    if (build.ROOT / relative).is_file() and relative not in declared:
                        missing.add(relative)
    assert not missing, sorted(missing)


def test_profile_entry_is_shipped_and_uses_readonly_config():
    from uuid import uuid4
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from scripts.prepare_deerflow_container import RUNTIME_FILES
    args = ContainerProfile("sha256:" + "a" * 64, str(uuid4()), str(uuid4())).create_args()
    assert args[-1].removeprefix("/opt/ceo/") in RUNTIME_FILES
    assert "DEER_FLOW_CONFIG_PATH=/opt/ceo/deerflow-config.json" in args


def test_missing_required_runtime_file_refuses_publication(tmp_path, monkeypatch):
    import scripts.prepare_deerflow_container as build
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build, "RUNTIME_FILES", ("packages/contracts/required.py",))
    source = tmp_path / build.PINNED_ARCHIVE_PATH
    source.parent.mkdir(parents=True)
    digest = archive(source, [(name, b"source", tarfile.REGTYPE) for name in (
        "backend/pyproject.toml", "backend/uv.lock", "backend/README.md")])
    monkeypatch.setattr(build, "PINNED_ARCHIVE_SHA256", digest)
    template = tmp_path / "deploy/deerflow-l2/Dockerfile"
    template.parent.mkdir(parents=True)
    template.write_text("FROM fixed@sha256:example")
    with pytest.raises(ValueError, match="required"):
        build.stage_context(source, digest, tmp_path / "context")
    assert not (tmp_path / "context").exists()


def test_checkpoint_schema_and_new_runtime_modes_are_shipped():
    import scripts.prepare_deerflow_container as build
    required = {
        "adapters/executors/deerflow/container_checkpoint.py",
        "adapters/executors/deerflow/container_checkpoint_io.py",
        "adapters/executors/deerflow/container_checkpoint_native.py",
        "adapters/executors/deerflow/container_broker.py",
        "adapters/executors/deerflow/broker_model.py",
        "packages/contracts/deerflow_inference.py",
        "deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json",
    }
    assert required.issubset(set(build.RUNTIME_FILES))
    schema = build.ROOT / "deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json"
    assert hashlib.sha256(schema.read_bytes()).hexdigest() == "eae7eeb5adb3bf62637bccd67f86601130c93d6bfa3d7c77ca28c275e307ca29"
