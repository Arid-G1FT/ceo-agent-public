"""Bind the existing private stdio channel to the Kernel's Railway volume."""
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from uuid import UUID


def release_binding(env):
    deployment = env.get("RAILWAY_DEPLOYMENT_ID", "")
    revision = env.get("RAILWAY_GIT_COMMIT_SHA", "")
    if (str(UUID(deployment)) != deployment or not re.fullmatch("[0-9a-f]{40}", revision)
            or env.get("RAILWAY_VOLUME_MOUNT_PATH") != "/data"):
        raise ValueError("Invalid Railway release binding")
    return deployment, sha256(("railway-git:" + revision).encode()).hexdigest()


def bootstrap(scope_id):
    import pwd
    import signal
    from deerflow_stdio import _directory, _read_private_at, _validate_scope, _claim_scope_at, _drop_privileges

    deployment, release = release_binding(os.environ)
    if not Path("/data").is_mount():
        raise ValueError("Missing dedicated volume")
    account = pwd.getpwnam("nobody")
    with _directory("/data", uid=0) as volume:
        if os.fstat(volume).st_mode & 0o022:
            raise ValueError("Insecure volume root")
        with _directory("kernel", parent=volume, uid=account.pw_uid, mode=0o700) as data:
            info = os.stat("kernel.sqlite3", dir_fd=data, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid or info.st_nlink != 1:
                raise ValueError("Invalid Kernel database")
        with _directory("operator-scopes", parent=volume, uid=0, mode=0o700) as scopes:
            raw = _read_private_at(scopes, scope_id + ".json")
            now = datetime.now(timezone.utc)
            values, scope_hash = _validate_scope(raw, scope_id=scope_id, release_sha256=release,
                                                  deployment_id=deployment, now=now)
            seconds = (values["expires_at"] - now).total_seconds()
            if not 0 < seconds <= 900:
                raise ValueError("Scope lifetime exceeds the channel limit")
            _claim_scope_at(scopes, scope_id)
            os.fsync(scopes)
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
    signal.setitimer(signal.ITIMER_REAL, seconds)
    os.environ.clear()
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_DB="/data/kernel/kernel.sqlite3",
                      CEO_AGENT_ARTIFACTS="/data/kernel/artifacts", CEO_AGENT_BACKUPS="/data/kernel/backups",
                      CEO_AGENT_LEDGER="/data/kernel/real-usage-ledger.json",
                      CEO_AGENT_MAX_REQUESTS="0", CEO_AGENT_MAX_TOKENS="0",
                      HOME="/data/kernel", PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
    _drop_privileges(account.pw_uid, account.pw_gid)
    return values, release, scope_hash
