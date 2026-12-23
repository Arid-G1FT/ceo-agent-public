"""Create an unprivileged first project without importing any previous installation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import errno
import os
import sys

from services.control_plane.local_workbench import identify
from services.control_plane.planning.engineering import register
from services.control_plane.store import Store
from services.control_plane.system_ops import snapshot_records, verify_references


def _publish_directory(source: Path, destination: Path) -> None:
    """Commit the whole directory only if its destination does not yet exist."""
    if os.name == "nt":
        # Unlike POSIX rename, Windows os.rename never replaces an existing path.
        os.rename(source, destination)
        return
    if sys.platform.startswith("linux"):
        import ctypes as ct
        libc = ct.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is not None:
            renameat2.argtypes = [ct.c_int, ct.c_char_p, ct.c_int, ct.c_char_p, ct.c_uint]
            renameat2.restype = ct.c_int
            # Absolute paths ignore dirfd (AT_FDCWD = -100); RENAME_NOREPLACE = 1.
            if renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1) == 0:
                return
            error = ct.get_errno()
            if error not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
                raise OSError(error, os.strerror(error), str(destination))
    raise OSError(errno.ENOTSUP, "filesystem lacks atomic no-replace directory publication")


def first_instance(directory: Path, goal: str):
    # This is not an upgrade or a project recovery. Only a new, local directory
    # outside the release tree can become the destination.
    root = Path(__file__).resolve().parents[1]
    if os.name == "nt" and any(
            part.endswith((" ", ".")) or any(c in '<>:"|?*' or ord(c) < 32 for c in part)
            or (os.path.isreserved(part) if hasattr(os.path, "isreserved") else Path(part).is_reserved())
            for part in directory.parts[1:]):
        raise ValueError("choose an ordinary local directory name")
    if (not directory.is_absolute() or not directory.name or ".." in directory.parts
            or str(directory).startswith(("//", "\\\\")) or directory == root or root in directory.parents):
        raise ValueError("choose a new absolute local directory outside the release checkout")
    if directory.parent.resolve(strict=True) != directory.parent or not directory.parent.is_dir():
        raise ValueError("use an existing, trusted parent directory without links")
    if os.path.lexists(directory):
        raise FileExistsError("instance directory already exists; use the existing installation or migration")
    target = directory / "kernel.sqlite3"
    with TemporaryDirectory(prefix=".ceo-initialize-", dir=directory.parent) as tmp:
        candidate = Path(tmp) / "instance"
        candidate.mkdir(mode=0o700)
        staged = candidate / "kernel.sqlite3"
        staged.touch(mode=0o600, exist_ok=False)
        store = Store(staged)  # Explicit file; never use another instance's database.
        result = register(store, key=str(uuid4()), goal=goal)
        instance = identify(store)
        with store.connect() as conn:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("new local database failed its integrity check")
            verify_references(snapshot_records(conn))
        if any(entry != staged for entry in staged.parent.iterdir()):
            raise RuntimeError("new database has unresolved sidecar files")
        # Never populate, inspect, or remove the destination. A competing creator
        # either wins the name or loses to the complete, already-verified directory.
        _publish_directory(candidate, directory)
    return {"database": str(target), "project": result["project_id"], "instance": instance,
            "stage": result["stage"], "authority": "NONE"}
