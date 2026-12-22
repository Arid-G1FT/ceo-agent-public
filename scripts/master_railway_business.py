"""Build the private validation release and its digest-pinned Railway start command."""
import hashlib
import io
import json
from datetime import datetime
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from uuid import UUID


PROJECT = "00000000-0000-4000-8000-000000000006"
ENVIRONMENT = "00000000-0000-4000-8000-000000000002"
SERVICE = "00000000-0000-4000-8000-000000000016"
BOOTSTRAP_SDK = "boto3==1.40.65"
MAX_BYTES = 4 * 1024 * 1024


def unpack_release(data, digest, directory):
    if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("release digest mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > 200 or sum(info.file_size for info in files) > MAX_BYTES:
            raise ValueError("release size limit")
        names = set()
        for info in files:
            name = info.filename
            parts = PurePosixPath(name).parts
            application_file = (name.endswith(".py") or name in ("requirements.txt", "railway.toml", "Dockerfile",
                "web/index.html", "web/icon.svg", "web/manifest.webmanifest", "web/sw.js")
                or re.fullmatch(r"web/assets/index-[A-Za-z0-9_-]+\.(?:js|css)", name))
            if (not re.fullmatch(r"[A-Za-z0-9_./-]+", name) or not parts or ".." in parts or
                    PurePosixPath(name).is_absolute() or name in names or info.is_dir() or
                    not application_file):
                raise ValueError("unexpected release member")
            names.add(name)
        if "volume_server.py" not in names:
            raise ValueError("missing volume server")
        archive.extractall(directory)


def application_environment(env):
    clean = {k: env[k] for k in (
        "RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT_ID", "RAILWAY_SERVICE_ID", "RAILWAY_DEPLOYMENT_ID",
        "RAILWAY_VOLUME_NAME", "RAILWAY_VOLUME_ID", "RAILWAY_VOLUME_MOUNT_PATH") if k in env}
    clean.update(PATH=os.defpath + os.pathsep + "/usr/local/bin", HOME="/tmp", LANG="C.UTF-8",
                 PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    window = env.get("CEO_AGENT_OFFLINE_WINDOW_UTC")
    if window:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", window):
            raise ValueError("invalid UTC window")
        datetime.strptime(window, "%Y-%m-%dT%H:%M:%SZ")
        clean["CEO_AGENT_OFFLINE_WINDOW_UTC"] = window
    return clean


def offsite_environment(env):
    recipient = env.get("CEO_OFFSITE_RECIPIENT")
    preflight = env.get("CEO_OFFSITE_PREFLIGHT") == "1"
    if not recipient and not preflight:
        return None
    refs = {"AWS_ACCESS_KEY_ID": "CEO_OFFSITE_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY": "CEO_OFFSITE_SECRET_ACCESS_KEY",
            "AWS_DEFAULT_REGION": "CEO_OFFSITE_REGION", "CEO_OFFSITE_BUCKET": "CEO_OFFSITE_BUCKET",
            "CEO_OFFSITE_ENDPOINT": "CEO_OFFSITE_ENDPOINT"}
    if ((recipient and not re.fullmatch(r"age1[023456789acdefghjklmnpqrstuvwxyz]{58}", recipient))
            or any(not env.get(key) for key in refs.values()) or env["CEO_OFFSITE_BUCKET"] == env.get("CEO_RELEASE_BUCKET")):
        raise ValueError("incomplete or invalid offsite destination configuration")
    clean = application_environment(env)
    clean.pop("CEO_AGENT_OFFLINE_WINDOW_UTC", None)
    clean.update({name: env[source] for name, source in refs.items()})
    clean["AWS_EC2_METADATA_DISABLED"] = "true"
    if recipient:
        clean["CEO_OFFSITE_RECIPIENT"] = recipient
    else:
        clean["CEO_OFFSITE_PREFLIGHT"] = "1"
    return clean


def supervise(business_command, business_env, backup_command, backup_env, *, interval=1, restart_delay=60):
    stop = False
    def stopping(*_):
        nonlocal stop
        stop = True
    handlers = {s: signal.signal(s, stopping) for s in (signal.SIGTERM, signal.SIGINT)}
    business = backup = None
    next_launch = 0
    try:
        business = subprocess.Popen(business_command, env=business_env, stdin=subprocess.DEVNULL)
        while not stop and business.poll() is None:
            if backup is not None and backup.poll() is not None:
                print("CEO_BACKUP_SUPERVISOR worker_exited=" + str(backup.returncode), flush=True)
                if os.name == "posix":
                    try:
                        os.killpg(backup.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                backup = None
                next_launch = time.monotonic() + restart_delay
            if backup is None and time.monotonic() >= next_launch:
                try:
                    backup = subprocess.Popen(backup_command, env=backup_env, stdin=subprocess.DEVNULL,
                                              start_new_session=os.name == "posix")
                except OSError:
                    print("CEO_BACKUP_SUPERVISOR state=launch_failed", flush=True)
                    next_launch = time.monotonic() + restart_delay
            time.sleep(interval)
        return 0 if stop else business.returncode
    finally:
        for process in (backup, business):
            if process is not None and process.poll() is None:
                if process is backup and os.name == "posix":
                    os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
                try:
                    process.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    if process is backup and os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.wait()
        for sig, previous in handlers.items():
            signal.signal(sig, previous)


def write_release_descriptor(directory, digest, deployment):
    if (re.fullmatch(r"[a-f0-9]{64}", digest) is None or str(UUID(deployment)) != deployment
            or re.fullmatch(r"ceo-release-[A-Za-z0-9_-]{8,64}", directory.name) is None):
        raise ValueError("invalid operator release binding")
    record = {"schema_version": "deerflow-release/v1", "release_sha256": digest,
              "deployment_id": deployment, "release_dir": str(directory.resolve()),
              "python_executable": sys.executable}
    fd = os.open(directory / ".deerflow-release.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(record, output, ensure_ascii=False, separators=(",", ":"))
        output.flush()
        os.fsync(output.fileno())


def start_cloud(digest):
    target = [os.environ.get(k) for k in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT_ID", "RAILWAY_SERVICE_ID")]
    volume = Path("/var/lib/ceo-validation")
    if (target != [PROJECT, ENVIRONMENT, SERVICE] or not re.fullmatch("[a-f0-9]{64}", digest)
            or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") != str(volume) or not volume.is_mount()):
        raise RuntimeError("unexpected deployment target")
    # The platform resolves bucket references. The application receives no bucket credentials.
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "CEO_RELEASE_BUCKET", "CEO_RELEASE_ENDPOINT", "AWS_DEFAULT_REGION"):
        if key not in os.environ:
            raise RuntimeError("missing Railway bucket reference: " + key)
    endpoint = urlsplit(os.environ["CEO_RELEASE_ENDPOINT"])
    if endpoint.scheme != "https" or not (endpoint.hostname or "").endswith(".storageapi.dev") or endpoint.username or endpoint.password:
        raise RuntimeError("unexpected S3 endpoint")
    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
    clean = application_environment(os.environ)
    print("CEO_RELEASE stage=install-sdk", flush=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
                    "--only-binary=:all:", BOOTSTRAP_SDK], env=clean, check=True)
    import boto3
    client = boto3.client("s3", endpoint_url=endpoint.geturl())
    blob = client.get_object(Bucket=os.environ["CEO_RELEASE_BUCKET"], Key=f"ceo-business-{digest}.zip")["Body"]
    try:
        data = blob.read(MAX_BYTES + 1)
    finally:
        blob.close()
    directory = Path(tempfile.mkdtemp(prefix="ceo-release-", dir="/tmp"))
    unpack_release(data, digest, directory)
    print("CEO_RELEASE verified_sha256=" + digest, flush=True)
    os.chdir(directory)
    directory.chmod(0o755)
    write_release_descriptor(directory, digest, os.environ.get("RAILWAY_DEPLOYMENT_ID", ""))
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
                    "--only-binary=:all:", "-r", "requirements.txt"], env=clean, check=True)
    # Only the standalone backup process gets the destination bucket binding.
    try:
        offsite = offsite_environment(os.environ)
    except ValueError:
        print("CEO_BACKUP state=invalid_configuration", flush=True)
    else:
        if offsite is not None and offsite.get("CEO_OFFSITE_PREFLIGHT") == "1":
            subprocess.Popen([sys.executable, "-B", "offsite_object.py", "--verify-transfer"],
                             env=offsite, stdin=subprocess.DEVNULL)
        elif offsite is not None:
            offsite["CEO_OFFSITE_RELEASE_SHA256"] = digest
            (directory / "ceo-release.zip").write_bytes(data)
            raise SystemExit(supervise([sys.executable, "volume_server.py"], clean,
                                       [sys.executable, "-B", "offsite_daily.py"], offsite))
        else:
            print("CEO_BACKUP state=awaiting_recipient", flush=True)
    os.execve(sys.executable, [sys.executable, "volume_server.py"], clean)


def package(destination, frontend_dir=None):
    root = Path(__file__).resolve().parents[1]
    destination.mkdir(parents=True, exist_ok=False)
    source = destination / "source"
    command = [sys.executable, str(root / "deploy/cloud-business/package.py"), str(source)]
    if frontend_dir is not None:
        command.extend(["--frontend-dir", str(frontend_dir)])
    subprocess.run(command, check=True)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                info = zipfile.ZipInfo(path.relative_to(source).as_posix())
                archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    data = stream.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory(dir=destination) as check:
        unpack_release(data, digest, check)
    key = f"ceo-business-{digest}.zip"
    (destination / key).write_bytes(data)
    # Include only the stdlib imports, target checks and immutable download launcher in service configuration.
    bootstrap = Path(__file__).read_text("utf-8").split("\ndef package(", 1)[0]
    # Railway's dashboard accepts a single command line.
    program = bootstrap + "\nstart_cloud(" + repr(digest) + ")"
    cmd = "python -u -c " + shlex.quote("exec(" + repr(program) + ")")
    (destination / "railway-start.txt").write_text(cmd, encoding="utf-8")
    print(json.dumps({"object": key, "sha256": digest, "bytes": len(data), "start_chars": len(cmd)}))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--frontend-dir", type=Path, help="include the app's built mobile frontend")
    args = parser.parse_args()
    package(args.destination.resolve(), args.frontend_dir)
