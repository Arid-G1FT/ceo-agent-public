"""Create an unprivileged first project without importing any previous installation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import os

from services.control_plane.local_workbench import identify
from services.control_plane.planning.engineering import register
from services.control_plane.store import Store
from services.control_plane.system_ops import snapshot_records, verify_references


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
        staged = Path(tmp) / "kernel.sqlite3"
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
        # No externally visible target until verification. mkdir and hard-link
        # both refuse an existing destination, including concurrent attempts.
        directory.mkdir(mode=0o700)
        try:
            if any(directory.iterdir()):
                raise FileExistsError("instance directory is no longer empty")
            os.link(staged, target)
        except OSError:
            # Never recursively remove a directory or overwrite another file.
            if not any(directory.iterdir()):
                directory.rmdir()
            raise
    return {"database": str(target), "project": result["project_id"], "instance": instance,
            "stage": result["stage"], "authority": "NONE"}
