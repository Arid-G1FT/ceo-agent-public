"""DF2B bootstrap admission and real Linux filesystem and UID checks."""

import asyncio
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest


SOURCE = Path(__file__).resolve().parents[1] / "deploy/cloud-business/deerflow_stdio.py"
HOST_SOURCE = SOURCE.parents[2] / "adapters/executors/deerflow/cloud_channel.py"
RELEASE_DIR = "/tmp/ceo-release-fixture123"
PYTHON = "/usr/local/bin/python"
SCOPE_ID = "12345678-1234-4000-8000-123456789012"
DEPLOYMENT = "12345678-1234-4000-8000-123456789013"
RELEASE_HASH = "a" * 64
SCOPE_HASH = "b" * 64
NONCE = "c" * 32
TARGET = {
    "RAILWAY_PROJECT_ID": "00000000-0000-4000-8000-000000000006",
    "RAILWAY_ENVIRONMENT_ID": "00000000-0000-4000-8000-000000000002",
    "RAILWAY_SERVICE_ID": "00000000-0000-4000-8000-000000000016",
    "RAILWAY_VOLUME_NAME": "ceo-example-volume",
    "RAILWAY_VOLUME_MOUNT_PATH": "/var/lib/ceo-validation",
    "RAILWAY_DEPLOYMENT_ID": DEPLOYMENT,
}
MOUNTINFO = "42 32 0:39 / /var/lib/ceo-validation rw - tmpfs fixture rw\n"
NOW = datetime(2026, 11, 25, tzinfo=timezone.utc)


@pytest.fixture
def bootstrap():
    spec = spec_from_file_location("deerflow_stdio", SOURCE)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def release_bytes(**changes):
    descriptor = {"schema_version": "deerflow-release/v1", "release_sha256": RELEASE_HASH,
                  "deployment_id": DEPLOYMENT, "release_dir": RELEASE_DIR, "python_executable": PYTHON}
    descriptor.update(changes)
    return json.dumps(descriptor).encode()


def scope_values(**changes):
    values = {"project_id": SCOPE_ID, "task_id": DEPLOYMENT, "role": "worker", "max_requests": 6,
              "claim_key": "fixture", "identity": {"agent_id": "fixture", "harness": "codex",
              "provider_session_id": "synthetic"}, "expires_at": (NOW + timedelta(minutes=2)).isoformat()}
    values.update(changes)
    return values


def scope_bytes(**changes):
    record = {"schema_version": "deerflow-operator-scope/v1", "scope_id": SCOPE_ID,
              "release_sha256": RELEASE_HASH, "deployment_id": DEPLOYMENT, "scope": scope_values()}
    record.update(changes)
    return json.dumps(record, indent=2).encode()


def validate_release(bootstrap, raw, **changes):
    args = dict(release_dir=RELEASE_DIR, executable=PYTHON, env=TARGET, mountinfo=MOUNTINFO)
    args.update(changes)
    return bootstrap._validate_release(raw, **args)


@pytest.mark.parametrize("key", [*TARGET, "mountinfo", "executable", "release_dir"])
def test_release_rejects_mismatched_target_or_process(bootstrap, key):
    changes = {key: "mismatch"} if key not in TARGET else {"env": TARGET | {key: "mismatch"}}
    with pytest.raises(ValueError):
        validate_release(bootstrap, release_bytes(), **changes)


@pytest.mark.parametrize("raw", [release_bytes(unknown=True), release_bytes(release_sha256="A" * 64),
    release_bytes(deployment_id=SCOPE_ID), release_bytes(release_dir="/tmp/another-release"),
    release_bytes(python_executable="/tmp/other-python"), release_bytes(schema_version="unknown"),
    release_bytes().replace(b'{', b'{"release_dir":"shadowed",', 1)])
def test_release_rejects_unbound_or_ambiguous_descriptor(bootstrap, raw):
    with pytest.raises(ValueError):
        validate_release(bootstrap, raw)


def validate_scope(bootstrap, raw):
    return bootstrap._validate_scope(raw, scope_id=SCOPE_ID, release_sha256=RELEASE_HASH,
                                     deployment_id=DEPLOYMENT, now=NOW)


@pytest.mark.parametrize("raw", [scope_bytes(scope_id=DEPLOYMENT), scope_bytes(release_sha256=SCOPE_HASH),
    scope_bytes(deployment_id=SCOPE_ID), scope_bytes(extra={}), scope_bytes(scope=scope_values(extra=True)),
    scope_bytes(scope=scope_values(expires_at=NOW.isoformat())),
    scope_bytes(scope=scope_values(expires_at="2026-11-25T00:01:00")),
    scope_bytes().replace(b'"role": "worker"', b'"role": "reviewer", "role": "worker"'),
    b" " * 16385, b"\xff"])
def test_scope_rejects_wrong_authority_and_expired_or_ambiguous_records(bootstrap, raw):
    with pytest.raises(ValueError):
        validate_scope(bootstrap, raw)


def test_valid_scope_uses_exact_file_bytes_for_handshake_binding(bootstrap):
    from hashlib import sha256

    raw = scope_bytes()
    values, digest = validate_scope(bootstrap, raw)
    assert validate_release(bootstrap, release_bytes()) == RELEASE_HASH
    assert values == scope_values(expires_at=NOW + timedelta(minutes=2))
    assert digest == sha256(raw).hexdigest()
    assert digest != validate_scope(bootstrap, raw + b"\n")[1]


def test_runtime_environment_is_an_exact_allowlist(bootstrap, monkeypatch):
    for key in ("AWS_SECRET_ACCESS_KEY", "KIMI_API_KEY", "NTFY_TOKEN", "PGPASSWORD", "PGSERVICE", "PYTHONPATH"):
        monkeypatch.setenv(key, "synthetic")
    env = bootstrap._runtime_environment(DEPLOYMENT)
    business = "/var/lib/ceo-validation/business-v1"
    assert env == {
        "PGHOST": business + "/socket", "PGPORT": "5432", "PGUSER": "ceo_validation_api",
        "PGDATABASE": "ceo_validation_business", "PGPASSFILE": business + "/no-pgpass",
        "CEO_AGENT_DB_BACKEND": "postgres", "CEO_AGENT_DB_EXISTING_ONLY": "1",
        "CEO_AGENT_ARTIFACTS": business + "/reports", "RAILWAY_DEPLOYMENT_ID": DEPLOYMENT,
        "HOME": business, "PATH": "/usr/bin:/bin:/usr/local/bin", "LANG": "C.UTF-8",
    }


@pytest.mark.parametrize("database_ready", [False, True])
def test_only_existing_local_database_can_reach_existing_channel(bootstrap, monkeypatch, database_ready):
    calls = []
    source, sink = object(), object()

    def check_database():
        calls.append("check database")
        if not database_ready:
            raise ValueError("synthetic missing schema")

    def store():
        calls.append("Store")
        return "store"

    async def serve(channel, reader, writer, **binding):
        assert (reader, writer) == (source, sink)
        assert channel == (scope_values(), "store")
        assert binding == dict(nonce=NONCE, release_sha256=RELEASE_HASH, scope_sha256=SCOPE_HASH)
        calls.append("serve_stdio")

    monkeypatch.setattr(bootstrap, "_check_database", check_database)
    monkeypatch.setitem(sys.modules, "services.control_plane.store", SimpleNamespace(Store=store))
    monkeypatch.setitem(sys.modules, "deerflow_operator", SimpleNamespace(OperatorScope=lambda **kwargs: kwargs))
    monkeypatch.setitem(sys.modules, "deerflow_channel",
                        SimpleNamespace(OperatorChannel=lambda *args: args, serve_stdio=serve))
    operation = bootstrap._serve(scope_values(), source, sink, nonce=NONCE,
                                 release_sha256=RELEASE_HASH, scope_sha256=SCOPE_HASH)
    if database_ready:
        asyncio.run(operation)
        assert calls == ["check database", "Store", "serve_stdio"]
    else:
        with pytest.raises(ValueError, match="missing schema"):
            asyncio.run(operation)
        assert calls == ["check database"]


def test_linux_private_records_replay_and_permanent_privilege_drop():
    # Only the child drops privileges. Everything in this probe is synthetic.
    assert SOURCE.is_file(), SOURCE
    probe = r'''
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import pwd
from stat import S_IMODE
from subprocess import run
import sys
from tempfile import TemporaryDirectory

spec = spec_from_file_location("deerflow_stdio", sys.argv[1])
boot = module_from_spec(spec)
spec.loader.exec_module(boot)
scope_id = sys.argv[2]
account = pwd.getpwnam("nobody")

def reject(method, *args):
    try:
        method(*args)
    except (OSError, ValueError):
        return
    raise AssertionError("unsafe operation accepted")

with TemporaryDirectory(dir="/tmp") as directory:
    path = Path(directory)
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        name = scope_id + ".json"
        record = path / name
        record.write_bytes(b"fixture")
        record.chmod(0o600)
        assert boot._read_private_at(fd, name) == b"fixture"
        record.chmod(0o644)
        reject(boot._read_private_at, fd, name)
        record.chmod(0o600)
        os.chown(record, account.pw_uid, account.pw_gid)
        reject(boot._read_private_at, fd, name)
        os.chown(record, 0, 0)
        record.write_bytes(b"x" * 16385)
        reject(boot._read_private_at, fd, name)
        (path / "link").symlink_to(record)
        reject(boot._read_private_at, fd, "link")
        os.mkfifo(path / "fifo", 0o600)
        reject(boot._read_private_at, fd, "fifo")
        boot._claim_scope_at(fd, scope_id)
        consumed = (path / (scope_id + ".claimed")).stat()
        assert consumed.st_uid == 0 and S_IMODE(consumed.st_mode) == 0o600
        reject(boot._claim_scope_at, fd, scope_id)
        assert record.exists()
    finally:
        os.close(fd)

code = """
import os, sys, pwd
from importlib.util import module_from_spec, spec_from_file_location
spec = spec_from_file_location('deerflow_stdio', sys.argv[1])
boot = module_from_spec(spec)
spec.loader.exec_module(boot)
account = pwd.getpwnam('nobody')
os.setgroups([0])
boot._drop_privileges(account.pw_uid, account.pw_gid)
assert os.getresuid() == (account.pw_uid,) * 3
assert os.getresgid() == (account.pw_gid,) * 3
assert os.getgroups() == []
try:
    os.setuid(0)
except PermissionError:
    pass
else:
    raise AssertionError('regained root UID')
"""
run([sys.executable, "-I", "-B", "-c", code, sys.argv[1]], check=True, timeout=10)

# Exercise the literal first-stage code used in the real SSH command. This
# process is container PID 1, so /proc/1/cwd is real rather than mocked.
import ast
from hashlib import sha256
import json
assert os.getpid() == 1
tree = ast.parse(Path(sys.argv[3]).read_text(encoding="utf-8"))
guard = ast.literal_eval(next(n.value for n in tree.body if isinstance(n, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == "_ENTRY_BOOTSTRAP" for t in n.targets)))
with TemporaryDirectory(prefix="ceo-release-", dir="/tmp") as directory:
    release = Path(directory)
    release.chmod(0o755)
    entry = release / "deerflow_stdio.py"
    marker = release / "scope.claimed"
    source = b"""import json, pathlib, sys
pathlib.Path("scope.claimed").write_text("loaded", encoding="utf-8")
print(json.dumps({"file": __file__, "name": __name__, "argv": sys.argv, "stdin": sys.stdin.buffer.read().decode()}))
"""
    entry.write_bytes(source)
    entry.chmod(0o644)
    digest = sha256(source).hexdigest()
    nonce = "c" * 32
    frame = b'{"seq":1}\n'
    def launch(name=None, expected=None):
        return run([sys.executable, "-I", "-B", "-c", guard, name or release.name,
                    expected or digest, scope_id, nonce], input=frame, capture_output=True, timeout=5)
    def refused(**changes):
        result = launch(**changes)
        assert result.returncode == 1 and result.stdout == b"", result
        assert not marker.exists(), "untrusted entry consumed scope before admission"
    original = os.getcwd()
    os.chdir(release)
    try:
        refused(name="ceo-release-stale123")
        refused(expected="0" * 64)
        entry.chmod(0o666)
        refused()
        entry.chmod(0o644)
        os.chown(entry, account.pw_uid, account.pw_gid)
        refused()
        os.chown(entry, 0, 0)
        target = release / "target.py"
        entry.rename(target)
        entry.symlink_to(target)
        refused()
        entry.unlink()
        target.rename(entry)
        passed = launch()
        assert passed.returncode == 0, passed.stderr
        assert marker.read_text() == "loaded"
        assert json.loads(passed.stdout) == {"file": str(entry), "name": "__main__",
            "argv": [str(entry), scope_id, nonce], "stdin": frame.decode()}
    finally:
        os.chdir(original)
'''
    if sys.platform in ("linux", "win32"):
        docker = (["C:/Program Files/Docker/Docker/resources/bin/docker.exe", "--host",
                  "npipe:////./pipe/dockerDesktopLinuxEngine"] if sys.platform == "win32" else ["docker"])
        name = f"ceo-bootstrap-check-{uuid4()}"
        command = docker + ["run", "--name", name, "--pull", "never", "--rm", "--network", "none",
            "--read-only", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "SETUID",
            "--cap-add", "SETGID", "--pids-limit", "64", "--memory", "256m", "--cpus", "1",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=16777216,mode=1777",
            "--mount", f"type=bind,source={SOURCE.parent},target=/input,readonly",
            "--mount", f"type=bind,source={HOST_SOURCE},target=/host_cloud_channel.py,readonly",
            "python@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3",
            "python", "-I", "-B", "-c", probe, "/input/deerflow_stdio.py", SCOPE_ID, "/host_cloud_channel.py"]
        timed_out = False
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=45)
        except subprocess.TimeoutExpired:
            timed_out = True
            raise
        finally:
            if timed_out:
                subprocess.run(docker + ["rm", "-f", name], capture_output=True, timeout=10)
    else:
        pytest.fail(f"No Linux bootstrap probe configured for {sys.platform}")
    assert completed.returncode == 0, completed.stderr
