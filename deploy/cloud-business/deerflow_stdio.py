"""Open one authenticated DeerFlow session against the existing Railway business store."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys


_MOUNT = "/var/lib/ceo-validation"
_BUSINESS = _MOUNT + "/business-v1"
_DATABASE = "ceo_validation_business"
_APP_USER = "ceo_validation_api"
_PYTHON = "/usr/local/bin/python"
_TARGET = {
    "RAILWAY_PROJECT_ID": "00000000-0000-4000-8000-000000000006",
    "RAILWAY_ENVIRONMENT_ID": "00000000-0000-4000-8000-000000000002",
    "RAILWAY_SERVICE_ID": "00000000-0000-4000-8000-000000000016",
    "RAILWAY_VOLUME_NAME": "ceo-example-volume",
    "RAILWAY_VOLUME_MOUNT_PATH": _MOUNT,
}
_RELEASE_DIR = re.compile(r"/tmp/ceo-release-[A-Za-z0-9_-]{8,64}")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_MAX_RECORD = 16384
_MAX_SESSION_SECONDS = 900
_SCOPE_REQUIRED = {"project_id", "task_id", "identity", "role", "expires_at", "max_requests"}
_SCOPE_OPTIONAL = {"claim_key", "attempt_id"}


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in trusted record")
    return result


def _reject_constant(value):
    raise ValueError("Non-finite number in trusted record")


def _json_object(raw, fields):
    if not 0 < len(raw) <= _MAX_RECORD:
        raise ValueError("Invalid trusted record length")
    record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(record, dict) or set(record) != fields:
        raise ValueError("Invalid trusted record fields")
    return record


def _validate_release(raw, *, release_dir, executable, env, mountinfo):
    deployment = env.get("RAILWAY_DEPLOYMENT_ID", "")
    if (any(env.get(key) != value for key, value in _TARGET.items()) or not _UUID.fullmatch(deployment)
            or not any(len(fields) > 6 and fields[4] == _MOUNT for fields in
                       (line.split() for line in mountinfo.splitlines()))):
        raise ValueError("Unexpected Railway target")
    record = _json_object(raw, {"schema_version", "release_sha256", "deployment_id", "release_dir", "python_executable"})
    release_hash = record["release_sha256"]
    if (record["schema_version"] != "deerflow-release/v1" or record["deployment_id"] != deployment
            or record["release_dir"] != release_dir or not _RELEASE_DIR.fullmatch(release_dir)
            or record["python_executable"] != executable or executable != _PYTHON
            or not isinstance(release_hash, str) or not _SHA256.fullmatch(release_hash)):
        raise ValueError("Unexpected DeerFlow release")
    return release_hash


def _validate_scope(raw, *, scope_id, release_sha256, deployment_id, now):
    record = _json_object(raw, {"schema_version", "scope_id", "release_sha256", "deployment_id", "scope"})
    if (record["schema_version"] != "deerflow-operator-scope/v1" or record["scope_id"] != scope_id
            or record["release_sha256"] != release_sha256 or record["deployment_id"] != deployment_id):
        raise ValueError("Unexpected DeerFlow scope binding")
    scope = record["scope"]
    if (not isinstance(scope, dict) or not _SCOPE_REQUIRED <= scope.keys() <= _SCOPE_REQUIRED | _SCOPE_OPTIONAL
            or not isinstance(scope["expires_at"], str)):
        raise ValueError("Invalid DeerFlow scope fields")
    expires_at = datetime.fromisoformat(scope["expires_at"])
    if expires_at.utcoffset() is None or expires_at <= now:
        raise ValueError("Invalid or expired DeerFlow scope")
    return dict(scope, expires_at=expires_at), sha256(raw).hexdigest()


@contextmanager
def _directory(name, *, parent=None, uid=None, mode=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if ((uid is not None and info.st_uid != uid) or
                (mode is not None and stat.S_IMODE(info.st_mode) != mode)):
            raise ValueError("Unexpected directory owner or mode")
        yield fd
    finally:
        os.close(fd)


def _read_private_at(parent, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1 or not 0 < info.st_size <= _MAX_RECORD):
            raise ValueError("Unsafe trusted record")
        with os.fdopen(fd, "rb", closefd=False) as record:
            raw = record.read(_MAX_RECORD + 1)
        if len(raw) != info.st_size:
            raise ValueError("Trusted record changed while reading")
        return raw
    finally:
        os.close(fd)


def _claim_scope_at(parent, scope_id):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    os.close(os.open(scope_id + ".claimed", flags, 0o600, dir_fd=parent))


def _check_release_tree(directory):
    # The release was extracted by the digest-verifying root bootstrap.
    for _, directories, files, fd in os.fwalk(".", dir_fd=directory):
        for name in directories + files:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
                    or info.st_uid != 0 or info.st_mode & 0o022):
                raise ValueError("Release is writable by an untrusted user or contains a special file")


def _check_business(uid):
    with _directory(_MOUNT) as mount, _directory("business-v1", parent=mount, uid=uid, mode=0o700) as business:
        with _directory("socket", parent=business, uid=uid, mode=0o700) as sockets:
            fd = os.open(".s.PGSQL.5432", os.O_PATH | os.O_NOFOLLOW, dir_fd=sockets)
            try:
                info = os.fstat(fd)
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
                    raise ValueError("Unexpected PostgreSQL socket")
            finally:
                os.close(fd)
        try:
            os.stat("no-pgpass", dir_fd=business, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise ValueError("Unexpected PostgreSQL password file")


def _drop_privileges(uid, gid):
    if uid == 0 or gid == 0:
        raise ValueError("Invalid business identity")
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    if os.getresuid() != (uid,) * 3 or os.getresgid() != (gid,) * 3 or os.getgroups():
        raise ValueError("Failed to drop privileges")


def _runtime_environment(deployment):
    return {
        "PGHOST": _BUSINESS + "/socket", "PGPORT": "5432", "PGUSER": _APP_USER, "PGDATABASE": _DATABASE,
        "PGPASSFILE": _BUSINESS + "/no-pgpass", "CEO_AGENT_DB_BACKEND": "postgres",
        "CEO_AGENT_DB_EXISTING_ONLY": "1", "CEO_AGENT_ARTIFACTS": _BUSINESS + "/reports",
        "RAILWAY_DEPLOYMENT_ID": deployment, "HOME": _BUSINESS, "PATH": "/usr/bin:/bin:/usr/local/bin",
        "LANG": "C.UTF-8",
    }


def _check_database():
    if os.environ.get("CEO_AGENT_DB_BACKEND") == "sqlite":
        import sqlite3
        from contextlib import closing
        if os.environ.get("CEO_AGENT_DB") != "/data/kernel/kernel.sqlite3":
            raise ValueError("Unexpected cloud Kernel database")
        with closing(sqlite3.connect("file:/data/kernel/kernel.sqlite3?mode=ro", uri=True)) as database:
            database.execute("SELECT id, data FROM host_work_orders LIMIT 0")
        return
    import psycopg

    with psycopg.connect(host=_BUSINESS + "/socket", port=5432, user=_APP_USER, dbname=_DATABASE,
                         passfile=_BUSINESS + "/no-pgpass", connect_timeout=5,
                         options="-c search_path=pg_catalog -c default_transaction_read_only=on "
                                 "-c statement_timeout=5000") as connection:
        row = connection.execute(
            "SELECT current_database(), current_user, inet_server_addr() IS NULL, "
            "to_regclass('ceo_agent_kernel.schema_v1') IS NOT NULL"
        ).fetchone()
    if row != (_DATABASE, _APP_USER, True, True):
        raise ValueError("Expected existing local business database and schema")


async def _serve(scope_values, reader, writer, *, nonce, release_sha256, scope_sha256):
    from deerflow_operator import OperatorScope

    scope = OperatorScope(**scope_values)
    _check_database()
    from deerflow_channel import OperatorChannel, serve_stdio
    from services.control_plane.store import Store

    channel = OperatorChannel(scope, Store())
    await serve_stdio(channel, reader, writer, nonce=nonce, release_sha256=release_sha256, scope_sha256=scope_sha256)


class _OutputProtocol(asyncio.streams.FlowControlMixin):
    def __init__(self, loop):
        super().__init__(loop=loop)
        self._closed = loop.create_future()

    def connection_lost(self, exc):
        super().connection_lost(exc)
        if not self._closed.done():
            self._closed.set_result(None)

    def _get_close_waiter(self, stream):
        return self._closed


async def _stdio(scope_values, *, nonce, release_sha256, scope_sha256):
    from packages.contracts.deerflow_channel import MAX_FRAME

    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=MAX_FRAME)
    incoming, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    try:
        transport, protocol = await loop.connect_write_pipe(lambda: _OutputProtocol(loop), sys.stdout.buffer)
        writer = asyncio.StreamWriter(transport, protocol, None, loop)
        try:
            await _serve(scope_values, reader, writer, nonce=nonce, release_sha256=release_sha256,
                         scope_sha256=scope_sha256)
        finally:
            writer.close()
    finally:
        incoming.close()


def _bootstrap(scope_id):
    import pwd

    script = Path(__file__)
    release_dir = str(script.parent)
    if str(script) == "/app/deerflow_stdio.py":
        with _directory("/app", uid=0, mode=0o755) as release:
            _check_release_tree(release)
        sys.path.insert(0, "/app")
        from railway_scope import bootstrap
        return bootstrap(scope_id)
    if script.name != "deerflow_stdio.py" or not _RELEASE_DIR.fullmatch(release_dir):
        raise ValueError("Unexpected launcher path")
    deployment = os.environ.get("RAILWAY_DEPLOYMENT_ID", "")
    mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    with _directory("/tmp", uid=0) as tmp:
        if not os.fstat(tmp).st_mode & stat.S_ISVTX:
            raise ValueError("Unsafe release and scope parent")
        with _directory(script.parent.name, parent=tmp, uid=0, mode=0o755) as release:
            release_hash = _validate_release(_read_private_at(release, ".deerflow-release.json"),
                release_dir=release_dir, executable=sys.executable, env=os.environ, mountinfo=mountinfo)
            _check_release_tree(release)
            with _directory("ceo-operator-scopes", parent=tmp, uid=0, mode=0o700) as scopes:
                values, scope_hash = _validate_scope(_read_private_at(scopes, scope_id + ".json"), scope_id=scope_id,
                    release_sha256=release_hash, deployment_id=deployment, now=datetime.now(timezone.utc))
                _claim_scope_at(scopes, scope_id)
            os.fchdir(release)
    remaining = (values["expires_at"] - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        raise ValueError("DeerFlow scope expired")
    # The OS deadline also bounds blocking imports, DB drivers, and shutdown.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
    signal.setitimer(signal.ITIMER_REAL, min(remaining, _MAX_SESSION_SECONDS))
    account = pwd.getpwnam("nobody")
    _check_business(account.pw_uid)
    os.environ.clear()
    os.environ.update(_runtime_environment(deployment))
    _drop_privileges(account.pw_uid, account.pw_gid)
    sys.path.insert(0, release_dir)
    return values, release_hash, scope_hash


def main(argv):
    try:
        if (sys.platform != "linux" or os.getresuid() != (0, 0, 0) or not sys.flags.isolated
                or not sys.dont_write_bytecode or len(argv) != 2 or not _UUID.fullmatch(argv[0])
                or not _NONCE.fullmatch(argv[1]) or sys.stdin.isatty() or sys.stdout.isatty()):
            raise ValueError("Invalid DeerFlow launcher invocation")
        os.umask(0o077)
        scope, release_hash, scope_hash = _bootstrap(argv[0])
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_stdio(scope, nonce=argv[1], release_sha256=release_hash, scope_sha256=scope_hash))
        finally:
            loop.close()
        return 0
    except (Exception, KeyboardInterrupt):
        os.write(2, b"DeerFlow stdio ended; reconcile any unacknowledged request.\n")
        return 1


if __name__ == "__main__":
    # A cancelled Python task does not undo a committed synchronous DB operation.
    # Exit even if a worker thread is still winding down. The caller must reconcile.
    os._exit(main(sys.argv[1:]))
