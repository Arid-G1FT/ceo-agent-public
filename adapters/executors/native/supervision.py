"""Observe the owned process tree independently of the Kernel lease."""
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import tempfile
import time


def windows(argv, scratch, aid, live, env, deadline):
    from adapters.executors.deerflow.windows_job import WindowsJob
    with WindowsJob() as job:
        pid = job.start({"job_id": job.job_id, "state": "REGISTERED", "attempt_id": aid},
                        argv, scratch, env)
        members = {pid}
        while True:
            members.update(job.members())
            if job.accounting()["active"] == 0:
                reason = "EXITED"
                break
            if not live() or time.monotonic() >= deadline:
                reason = "TIMEOUT" if time.monotonic() >= deadline else "REVOKED"
                members.update(job.members())
                job.terminate()
                break
            time.sleep(0.05)
        return {"kind": "windows_job", "pid": pid, "job_id": job.job_id, "members": sorted(members),
                "termination": reason, **job.accounting()}


def linux(argv, scratch, live, env, deadline):
    def members():
        result = set()
        for file in Path("/proc").glob("[0-9]*/stat"):
            try:
                parts = file.read_text().rsplit(")", 1)[1].split()
                if int(parts[2]) == proc.pid and parts[0] != "Z":
                    result.add(int(file.parent.name))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
        return result
    with subprocess.Popen(argv, cwd=scratch, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        seen = {proc.pid}
        try:
            while proc.poll() is None:
                seen.update(members())
                if not live() or time.monotonic() >= deadline:
                    reason = "TIMEOUT" if time.monotonic() >= deadline else "REVOKED"
                    break
                time.sleep(0.05)
            else:
                reason = "EXITED"
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
        for _ in range(50):
            if not members():
                break
            time.sleep(0.05)
        return {"kind": "linux_process_group", "pid": proc.pid, "members": sorted(seen),
                "termination": reason, "active": len(members()), "exit_code": proc.returncode}


def unlock_owned(scratch, path):
    """Windows Git marks pack files read-only. Never change links or a shared inode."""
    if os.name != "nt" or not path.is_relative_to(scratch) or path.resolve() != path:
        return False
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY):
        return False
    path.chmod(stat.S_IWRITE)
    return True


def observe(argv, scratch, aid, live, extra_env, *, timeout, prompt=None):
    """Caller provides a newly allocated, empty directory under the system temp root."""
    scratch = Path(scratch).absolute()
    root = Path(tempfile.gettempdir()).resolve()
    if (scratch.resolve(strict=True) != scratch or not scratch.is_relative_to(root) or scratch == root
            or any(scratch.iterdir()) or not 0 < timeout < 350 or not Path(argv[0]).is_absolute()):
        raise ValueError("a fresh, bounded temporary job is required")
    env = {k: v for k, v in os.environ.items() if k.upper() in
           ("WINDIR", "SYSTEMROOT", "PATH", "PATHEXT", "COMSPEC", "SYSTEMDRIVE", "LANG")}
    env.update({k: str(scratch) for k in ("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "APPDATA",
                                         "LOCALAPPDATA", "CODEX_HOME", "CLAUDE_CONFIG_DIR")})
    env.update(extra_env)
    receipt = {"status": "UNAVAILABLE", "active": None, "scratch_removed": False}
    deadline = time.monotonic() + timeout
    try:
        if prompt is not None:
            (scratch / "request.json").write_text(prompt, encoding="utf8")
        if not live():
            receipt.update(termination="REVOKED", active=0)
        elif os.name == "nt":
            receipt.update(windows(argv, scratch, aid, live, env, deadline))
        elif Path("/proc/self/stat").is_file():
            receipt.update(linux(argv, scratch, live, env, deadline))
        else:
            raise RuntimeError("no verified local process supervisor")
        reply = scratch / "reply.json"
        if (receipt.get("termination") == "EXITED" and receipt["active"] == 0 and reply.is_file()
                and not reply.is_symlink() and reply.stat().st_nlink == 1 and reply.stat().st_size <= 1_000_000):
            receipt["reply"] = json.loads(reply.read_text(encoding="utf8"))
    finally:
        # Windows can report zero job members just before releasing the process CWD handle.
        until = time.monotonic() + 3
        while scratch.resolve() == scratch and scratch.is_relative_to(root) and not scratch.is_symlink():
            try:
                shutil.rmtree(scratch)
                break
            except PermissionError as error:
                if (getattr(error, "winerror", None) == 5 and error.filename and time.monotonic() < until
                        and unlock_owned(scratch, Path(error.filename))):
                    continue
                if getattr(error, "winerror", None) != 32 or time.monotonic() >= until:
                    raise
                time.sleep(0.05)
        receipt["scratch_removed"] = not scratch.exists()
    if receipt["scratch_removed"] and receipt["active"] == 0:
        receipt["status"] = "CLEANED"
    return receipt
