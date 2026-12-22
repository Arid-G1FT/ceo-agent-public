"""Start a single Kernel worker on a dedicated Railway volume."""
import os
from pathlib import Path
import pwd

import uvicorn


def main():
    mount = Path("/data")
    if not os.environ.get("RAILWAY_ENVIRONMENT_ID") or not mount.is_mount():
        raise SystemExit("A dedicated Railway environment and /data volume are required")
    if os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") != str(mount):
        raise SystemExit("Unexpected Railway volume mount path")
    state = mount / "kernel"
    account = pwd.getpwnam("nobody")
    os.umask(0o077)
    try:
        state.mkdir(mode=0o700)
    except FileExistsError:
        if state.is_symlink() or not state.is_dir() or state.stat().st_uid != account.pw_uid:
            raise SystemExit("Unexpected Kernel data directory")
    else:
        os.chown(state, account.pw_uid, account.pw_gid)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    uvicorn.run("services.control_plane.railway:create_cloud_app", factory=True,
                host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
                access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
