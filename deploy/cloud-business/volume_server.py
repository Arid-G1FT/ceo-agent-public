"""Serve the private synthetic business application on its designated Railway volume."""
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import time
from uuid import UUID


MOUNT = Path("/var/lib/ceo-validation")
TARGET = {
    "RAILWAY_PROJECT_ID": "00000000-0000-4000-8000-000000000006",
    "RAILWAY_ENVIRONMENT_ID": "00000000-0000-4000-8000-000000000002",
    "RAILWAY_SERVICE_ID": "00000000-0000-4000-8000-000000000016",
    "RAILWAY_VOLUME_NAME": "ceo-example-volume",
    "RAILWAY_VOLUME_MOUNT_PATH": "/var/lib/ceo-validation",
}
DATABASE = "ceo_validation_business"
APP_USER = "ceo_validation_api"
APP_DIR = Path(__file__).resolve().parent


def check_target(env, mountinfo):
    for key, value in TARGET.items():
        if env.get(key) != value:
            raise ValueError("target_mismatch_" + key)
    if not any(len(fields) > 6 and fields[4] == TARGET["RAILWAY_VOLUME_MOUNT_PATH"]
               for fields in (line.split() for line in mountinfo.splitlines())):
        raise ValueError("validation_volume_not_mounted")
    deployment = env.get("RAILWAY_DEPLOYMENT_ID", "")
    if str(UUID(deployment)) != deployment:
        raise ValueError("invalid_deployment_id")
    return deployment


def private_workspace():
    import pwd
    account = pwd.getpwnam("nobody") if os.geteuid() == 0 else pwd.getpwuid(os.geteuid())
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    root_fd = os.open(MOUNT, flags)
    try:
        created = True
        try:
            os.mkdir("business-v1", 0o700, dir_fd=root_fd)
        except FileExistsError:
            created = False
        child_fd = os.open("business-v1", flags, dir_fd=root_fd)
        try:
            if created and os.geteuid() == 0:
                os.fchown(child_fd, account.pw_uid, account.pw_gid)
            details = os.fstat(child_fd)
            if details.st_uid != account.pw_uid or stat.S_IMODE(details.st_mode) != 0o700:
                raise RuntimeError("unexpected_business_directory_owner_or_mode")
        finally:
            os.close(child_fd)
    finally:
        os.close(root_fd)
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
    return MOUNT / "business-v1"


@contextmanager
def writer(directory):
    import fcntl
    fd = os.open(directory / "writer.lock", os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def child(command, *, stop_signal=signal.SIGTERM, output=None):
    proc = subprocess.Popen(command, cwd=APP_DIR, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.send_signal(stop_signal)
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=8)


def configure_database(server):
    import psycopg
    deadline = time.monotonic() + 60
    while server.poll() is None and time.monotonic() < deadline:
        try:
            connection = psycopg.connect(dbname="postgres", user="ceo_validation_admin",
                                         connect_timeout=2, autocommit=True)
        except psycopg.OperationalError:
            time.sleep(0.2)
            continue
        with connection:
            if not connection.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (APP_USER,)).fetchone():
                connection.execute("CREATE ROLE ceo_validation_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE")
            if not connection.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DATABASE,)).fetchone():
                connection.execute("CREATE DATABASE ceo_validation_business OWNER ceo_validation_api")
            if connection.execute("SHOW listen_addresses").fetchone()[0] != "":
                raise RuntimeError("postgres_tcp_enabled")
            return connection.info.server_version
    raise RuntimeError("postgres_start_failed")


def http_ready(api, port):
    deadline = time.monotonic() + 45
    while api.poll() is None and time.monotonic() < deadline:
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/health")
            if conn.getresponse().status == 200:
                return
        except OSError:
            pass
        finally:
            conn.close()
        time.sleep(0.2)
    raise RuntimeError("business_api_start_failed")


def mobile_network_receipt():
    try:
        check = subprocess.run([sys.executable, "-B", "mobile_network_preflight.py"], cwd=APP_DIR, timeout=12,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding="utf-8")
        report = json.loads(check.stdout)
        if check.returncode in (0, 1) and isinstance(report, dict) and "control" in report and "derp" in report:
            return report
        state = "unavailable"
    except subprocess.TimeoutExpired:
        state = "timeout"
    except (OSError, ValueError):
        state = "unavailable"
    return {"state": state, "basic_https": False, "tailnet_authenticated": False, "phone_path_verified": False}


def log_mobile_network(deployment):
    print("CEO_MOBILE_NETWORK " + json.dumps({**mobile_network_receipt(), "deployment_id": deployment,
          "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)


def serve(directory, deployment):
    from pgserver._commands import POSTGRES_BIN_PATH
    from packages.contracts.schemas import now
    from services.control_plane.store import Store
    from fastapi import HTTPException
    import cloud_window
    process_started = now()
    window_request = os.environ.get("CEO_AGENT_OFFLINE_WINDOW_UTC")
    socket_dir = directory / "socket"
    socket_dir.mkdir(mode=0o700, exist_ok=True)
    if socket_dir.is_symlink() or stat.S_IMODE(socket_dir.stat().st_mode) != 0o700:
        raise RuntimeError("unsafe_private_socket_directory")
    # Start child services with only runtime paths and their explicit database binding.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "PYTHONPATH", "LD_LIBRARY_PATH", "PORT") if k in os.environ}
    os.environ.clear()
    os.environ.update(env, HOME=str(directory), PGHOST=str(socket_dir), PGPORT="5432", PGUSER=APP_USER,
                      PGDATABASE=DATABASE, PGPASSFILE=str(directory / "no-pgpass"),
                      CEO_AGENT_DB_BACKEND="postgres", PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
                      RAILWAY_DEPLOYMENT_ID=deployment, CEO_AGENT_ARTIFACTS=str(directory / "reports"))
    cluster = directory / "pgdata"
    if cluster.is_symlink():
        raise RuntimeError("unexpected_database_directory")
    if not cluster.exists():
        candidate = Path(tempfile.mkdtemp(prefix="initdb-", dir=directory))
        subprocess.run([POSTGRES_BIN_PATH / "initdb", "-D", candidate, "-U", "ceo_validation_admin",
                        "--encoding=UTF8", "--locale=C", "--auth-local=trust", "--auth-host=scram-sha-256"],
                       check=True, timeout=100, stdout=subprocess.DEVNULL)
        candidate.rename(cluster)
    port = int(os.environ.get("PORT", "8080"))
    with (directory / "postgres.log").open("ab") as pg_log, child(
        [POSTGRES_BIN_PATH / "postgres", "-D", cluster, "-c", "listen_addresses=",
         "-k", socket_dir, "-p", "5432", "-c", "unix_socket_permissions=0700",
         "-c", "shared_buffers=32MB", "-c", "max_connections=25"],
        stop_signal=signal.SIGINT, output=pg_log,
    ) as pg:
        version = configure_database(pg)
        with child([sys.executable, "-B", "business_server.py"]) as api:
            http_ready(api, port)
            receipt = directory / "business-receipt.json"
            mode = "read" if receipt.exists() else "write"
            verified = subprocess.run([sys.executable, "-B", "verify_business.py", mode, "--receipt", receipt,
                                       "--port", str(port)], cwd=APP_DIR, check=True, timeout=75,
                                      stdout=subprocess.PIPE, text=True, encoding="utf-8")
            result = json.loads(verified.stdout)
            public = {k: result[k] for k in ("first_deployment_id", "project_id", "task_id", "mode",
                                             "created_project", "created_plan", "anonymous_http")}
            print("CEO_BUSINESS " + json.dumps({**public, "deployment_id": deployment,
                                               "postgres_server_version_num": version,
                                               "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)
            index = APP_DIR / "web/index.html"
            if index.is_file():
                from private_mobile import readiness
                from verify_business import mobile_readiness
                print("CEO_MOBILE " + json.dumps({**mobile_readiness(port, index), "deployment_id": deployment,
                      "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)
                print("CEO_PRIVATE_MOBILE " + json.dumps({**readiness(port), "deployment_id": deployment,
                      "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)
                Thread(target=log_mobile_network, args=(deployment,), daemon=True).start()
            db = Store()
            window, rejected = cloud_window.restore_or_register(db, json.loads(receipt.read_text("utf-8")), window_request, now())
            if rejected:
                print("CEO_WINDOW " + json.dumps({"state": "request_rejected", "reason": rejected,
                                                  "deployment_id": deployment}), flush=True)
            if window:
                print("CEO_WINDOW " + json.dumps({**window, "state": "registered_or_restored",
                                                  "deployment_id": deployment}), flush=True)
            next_check = 0
            while pg.poll() is None and api.poll() is None:
                if window and time.monotonic() >= next_check:
                    try:
                        result = cloud_window.poll(db, window, now(), process_started, deployment)
                    except HTTPException as error:
                        if error.status_code != 409 or error.detail != "new execution is paused by the system safety gate":
                            raise
                        next_check = time.monotonic() + 15
                    else:
                        if result:
                            print("CEO_WINDOW " + json.dumps({**result, "deployment_id": deployment,
                                "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)
                            window = None
                time.sleep(1)
            raise RuntimeError("private_service_exited")


def main():
    def stopping(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    deployment = check_target(os.environ, Path("/proc/self/mountinfo").read_text())
    os.umask(0o077)
    directory = private_workspace()
    with writer(directory):
        serve(directory, deployment)


if __name__ == "__main__":
    main()
