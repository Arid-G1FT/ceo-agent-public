"""Operator-only ephemeral Tailscale Serve for the isolated mobile application."""
import argparse
import ctypes
import errno
from contextlib import contextmanager, ExitStack
import hashlib
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time


RELEASE = Path(__file__).resolve().parent
VERSION = "1.104.7"
ARCH = {"x86_64":"amd64", "aarch64":"arm64"}
SHA256 = {
    "amd64":"e56693ff74a64f2591b7e819c280635a100aae1ddfb0ef058fcd052b7cd8d16c",
    "arm64":"d6bed2720310b328b861f943d7b4016c5358a9bad60575eb51e8143b79068484",
}
GATEWAY_PORT = 19477
ALLOWED_TCP = (53, 443, GATEWAY_PORT)
DOWNLOAD_LIMIT = 64 * 1024 * 1024
LEASE_SECONDS = 2 * 60 * 60


def landlock_version():
    # Linux x86_64 and arm64 define create_ruleset/add_rule/restrict_self as 444/445/446.
    if sys.platform != "linux" or platform.machine() not in ARCH:
        return 0
    return max(0, ctypes.CDLL(None, use_errno=True).syscall(444, None, 0, 1))


def capabilities(business_port):
    abi = landlock_version()
    return {"mode":"operator_only", "landlock_abi":abi, "direct_business_tcp_blocked":abi >= 4 and business_port not in ALLOWED_TCP,
            "automatic_join":False, "phone_path_verified":False}


def readiness(business_port):
    receipt = capabilities(business_port)
    receipt.update(bounded_session_limit_seconds=LEASE_SECONDS,bounded_session_tmpfs=private_ram_available())
    if receipt["direct_business_tcp_blocked"]:
        try:
            probe = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "_probe_block", str(business_port)],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=3)
            receipt["direct_business_tcp_blocked"] = probe.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            receipt["direct_business_tcp_blocked"] = False
    return receipt


def restrict_daemon():
    """Allow direct connections to DNS, TLS and the dedicated mobile gateway only."""
    if landlock_version() < 4:
        raise RuntimeError("Linux Landlock TCP restrictions are unavailable")
    libc = ctypes.CDLL(None, use_errno=True)

    def check(result):
        if result < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return result

    connect_tcp = 1 << 1
    ruleset = (ctypes.c_uint64 * 2)(0, connect_tcp)
    fd = check(libc.syscall(444, ctypes.byref(ruleset), ctypes.sizeof(ruleset), 0))
    try:
        for port in ALLOWED_TCP:
            rule = (ctypes.c_uint64 * 2)(connect_tcp, port)
            check(libc.syscall(445, fd, 2, ctypes.byref(rule), 0))
        check(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        check(libc.syscall(446, fd, 0))
    finally:
        os.close(fd)


def gateway(web):
    from fastapi import FastAPI
    from starlette.routing import Mount
    from services.control_plane.mobile import mount_mobile

    # Mount no business router here. The two PWA launch aliases redirect locally to /mobile.
    empty = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app = mount_mobile(empty, web, empty.router.lifespan_context)
    app.router.routes[:] = [r for r in app.routes if not isinstance(r, Mount)]
    return app


def install_binaries(source, target, arch, digest):
    with source.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise ValueError("official package checksum mismatch")
    with tarfile.open(source, "r:gz") as archive:
        for name in ("tailscale", "tailscaled"):
            info = archive.getmember(f"tailscale_{VERSION}_{arch}/{name}")
            if not info.isfile() or not 0 < info.size <= 160 * 1024 * 1024:
                raise ValueError("invalid official binary member")
            with archive.extractfile(info) as src, (target / name).open("xb") as out:
                shutil.copyfileobj(src, out)
            (target / name).chmod(0o500)


def download(directory):
    arch = ARCH[platform.machine()]
    filename = f"tailscale_{VERSION}_{arch}.tgz"
    conn = HTTPSConnection("pkgs.tailscale.com", timeout=30)
    try:
        conn.request("GET", "/stable/" + filename)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("official distribution returned HTTP " + str(response.status))
        size = 0
        with (directory / filename).open("xb") as file:
            while chunk := response.read(64 * 1024):
                size += len(chunk)
                if size > DOWNLOAD_LIMIT:
                    raise ValueError("distribution exceeds size limit")
                file.write(chunk)
    finally:
        conn.close()
    install_binaries(directory / filename, directory, arch, SHA256[arch])


def has_memory_state_mount(mountinfo):
    types = []
    for line in mountinfo.splitlines():
        mount, sep, filesystem = line.partition(" - ")
        fields = mount.split()
        if sep and len(fields) > 4 and fields[4] == "/dev/shm":
            types.extend(filesystem.split()[:1])
    return types == ["tmpfs"]


def private_ram_available():
    try:
        return sys.platform == "linux" and has_memory_state_mount(Path("/proc/self/mountinfo").read_text())
    except OSError:
        return False


def commands(directory, *, state_directory=None):
    sock = "--socket=" + str(directory / "tailscaled.sock")
    daemon = [str(directory / "tailscaled"), "--tun=userspace-networking", "--state=mem:", sock,
              "--statedir=" + str(state_directory or directory), "--no-logs-no-support"]
    cli = [str(directory / "tailscale"), sock]
    up = [*cli, "up", "--accept-routes=false", "--accept-dns=false", "--ssh=false", "--timeout=5m",
          "--hostname=ceo-mobile-validation", "--advertise-tags=tag:ceo-mobile-validation"]
    serve = [*cli, "serve", "--https=443", f"http://127.0.0.1:{GATEWAY_PORT}"]
    return daemon, up, serve


def require_terminal():
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise RuntimeError("open a private interactive terminal to use this command")


def operator_environment():
    from volume_server import APP_USER, DATABASE, MOUNT, check_target
    import pwd

    check_target(os.environ, Path("/proc/self/mountinfo").read_text())
    os.umask(0o077)
    user = pwd.getpwnam("nobody")
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
    if os.geteuid() != user.pw_uid:
        raise RuntimeError("unexpected service user")
    directory = MOUNT / "business-v1"
    # The deployment's public configuration alone is supplied to the new children.
    # No login material, raw node status, cookie store, or host profile is consulted.
    os.environ.clear()
    os.environ.update(PATH=os.defpath + ":/usr/local/bin", HOME="/tmp", LANG="C.UTF-8",
                      PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1", CEO_AGENT_DB_BACKEND="postgres",
                      PGHOST=str(directory / "socket"), PGPORT="5432", PGDATABASE=DATABASE, PGUSER=APP_USER,
                      PGPASSFILE=str(directory / "no-pgpass"), CEO_AGENT_ARTIFACTS=str(directory / "reports"))


def parent_signal(sig):
    if ctypes.CDLL(None, use_errno=True).prctl(1, int(sig), 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "cannot guard child lifetime")


@contextmanager
def running(argv, **kwargs):
    parent = os.getpid()
    def guard():
        parent_signal(signal.SIGKILL)
        if os.getppid() != parent:
            os._exit(1)
    process = subprocess.Popen(argv, preexec_fn=guard, **kwargs)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@contextmanager
def mobile_stack(business_port, *, ram_state=False):
    if not readiness(business_port)["direct_business_tcp_blocked"]:
        raise RuntimeError("cannot isolate the current business port; private ingress remains disabled")
    # Reserve the backend listener before the daemon is allowed to start.
    with socket.socket() as listener, tempfile.TemporaryDirectory(prefix="ceo-mobile-") as name, ExitStack() as storage:
        listener.bind(("127.0.0.1", GATEWAY_PORT))
        listener.listen(32)
        directory = Path(name)
        state = directory
        if ram_state:
            if not private_ram_available():
                raise RuntimeError("the time-limited session requires a tmpfs state directory")
            state = Path(storage.enter_context(tempfile.TemporaryDirectory(prefix="ceo-mobile-state-",dir="/dev/shm")))
        download(directory)
        child_cmd = [sys.executable, "-B", str(Path(__file__).resolve())]
        quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with running([*child_cmd, "_gateway", str(listener.fileno())], pass_fds=(listener.fileno(),), **quiet) as api:
            listener.close()
            from http.client import HTTPConnection
            deadline = time.monotonic() + 12
            while api.poll() is None and time.monotonic() < deadline:
                conn = HTTPConnection("127.0.0.1", GATEWAY_PORT, timeout=1)
                try:
                    conn.request("GET", "/mobile")
                    if conn.getresponse().status == 200:
                        break
                except OSError:
                    pass
                finally:
                    conn.close()
                time.sleep(0.2)
            else:
                raise RuntimeError("the isolated mobile application did not start")
            with running([*child_cmd, "_daemon", str(directory), str(state)], **quiet) as node:
                end = time.monotonic() + 15
                while not (directory / "tailscaled.sock").is_socket():
                    if node.poll() is not None or time.monotonic() >= end:
                        raise RuntimeError("the private daemon did not start")
                    time.sleep(0.2)
                try:
                    yield directory, api, node
                finally:
                    # Close the application first. Revoke this in-memory node while
                    # its local API is still reachable, without saving CLI output.
                    api.terminate()
                    try:
                        subprocess.run([str(directory/"tailscale"),"--socket="+str(directory/"tailscaled.sock"),"logout"],
                                       timeout=4, **quiet)
                    except (OSError,subprocess.TimeoutExpired):
                        pass


def operate(business_port):
    with mobile_stack(business_port) as (directory, api, node):
        _, up, serve = commands(directory)
        subprocess.run(up, check=True)  # Owner sees the login URL in this terminal.
        with running(serve) as server:
            while all(p.poll() is None for p in (api, node, server)):
                time.sleep(0.5)
            if server.poll() != 0 or api.poll() is not None or node.poll() is not None:
                raise RuntimeError("private mobile session ended")


def serve_url(config):
    # tailscale's foreground Serve config is nested under its client session ID.
    if not isinstance(config,dict):
        return None
    configs = [config, *(config.get("Foreground") or {}).values()]
    active = [row for row in configs if row.get("Web") or row.get("TCP")]
    if (len(active) != 1 or any(any((row.get("AllowFunnel") or {}).values()) or row.get("Services") for row in configs)):
        return None
    row = active[0]
    if row.get("TCP") != {"443":{"HTTPS":True}} or len(row.get("Web", {})) != 1:
        return None
    (host, web), = row["Web"].items()
    handler = web.get("Handlers", {}).get("/", {})
    if (re.fullmatch(r"[a-z0-9.-]+\.ts\.net:443", host)
            and set(web.get("Handlers", {})) == {"/"} and set(handler) == {"Proxy"}
            and handler["Proxy"].rstrip("/") == f"http://127.0.0.1:{GATEWAY_PORT}"):
        return "https://"+host.removesuffix(":443")+"/mobile"
    return None


def configured_url(directory):
    cli = [str(directory/"tailscale"), "--socket="+str(directory/"tailscaled.sock")]
    result = subprocess.run([*cli,"serve","status","--json"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    return serve_url(json.loads(result.stdout)) if result.returncode == 0 else None


def lease_address():
    # Abstract Linux sockets disappear with their last descriptor, including after a crash.
    return "\0ceo-mobile-private-lease-v1-"+str(os.geteuid())


def lease_clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def supervise_lease(owner, control, business_port):
    with mobile_stack(business_port,ram_state=True) as (directory, api, node):
        owner.send(os.fsencode(directory))
        owner.settimeout(330)
        if owner.recv(16) != b"2H":
            return
        deadline = lease_clock()+LEASE_SECONDS
        quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with running(commands(directory)[2], **quiet) as server:
            ready_by = lease_clock()+15
            while lease_clock() < ready_by and all(p.poll() is None for p in (api,node,server)):
                url = configured_url(directory)
                if url:
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("private HTTPS configuration was not verified")
            parent_signal(0)
            owner.send(url.encode("ascii"))
            owner.close()
            while all(p.poll() is None for p in (api,node,server)):
                remaining = deadline-lease_clock()
                if remaining <= 0:
                    break
                control.settimeout(min(remaining, .3))
                try:
                    peer, _ = control.accept()
                except TimeoutError:
                    continue
                with peer:
                    _, uid, _ = struct.unpack("3i",peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                    if uid != os.geteuid():
                        continue
                    peer.settimeout(min(remaining,.3))
                    try:
                        action = peer.recv(16)
                        if action == b"stop":
                            peer.send(b'{"state":"stopping"}')
                            break
                        if action == b"status":
                            peer.send(json.dumps({"state":"active","remaining_seconds":int(remaining),
                                                  "phone_url":url}).encode("ascii"))
                    except OSError:
                        continue
            api.terminate()


def stop_on_signal(*_):
    raise KeyboardInterrupt()


def open_lease(business_port):
    with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as control:
        try:
            control.bind(lease_address())
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise RuntimeError("a bounded phone session already exists") from None
            raise
        control.listen(4)
        caller, owner = socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        parent = os.getpid()
        pid = os.fork()
        if pid == 0:
            caller.close()
            try:
                os.setsid()
                for sig in (signal.SIGTERM,signal.SIGHUP,signal.SIGINT):
                    signal.signal(sig,stop_on_signal)
                parent_signal(signal.SIGTERM)
                if os.getppid() != parent:
                    os._exit(1)
                with open(os.devnull,"r+b",buffering=0) as null:
                    for fd in (0,1,2):
                        os.dup2(null.fileno(),fd)
                with owner, control:
                    supervise_lease(owner,control,business_port)
            except BaseException:
                os._exit(1)
            os._exit(0)
        owner.close()
        control.close()
        armed = False
        try:
            with caller:
                name = caller.recv(4096)
                if not name:
                    raise RuntimeError("the isolated cloud phone session did not start")
                with running(commands(Path(os.fsdecode(name)))[1]) as login:
                    if login.wait() != 0:
                        raise RuntimeError("interactive Tailscale login did not complete")
                if input("After login, enter 2H to keep the cloud phone session for up to two hours: ").strip() != "2H":
                    return
                caller.send(b"2H")
                caller.settimeout(25)
                address = caller.recv(4096)
                if not address:
                    raise RuntimeError("the time-limited private HTTPS session did not start")
                armed = True
                print("Active for up to two hours. You may close this terminal.\n"+address.decode("ascii"), flush=True)
                return True
        finally:
            if not armed:
                try:
                    os.kill(pid,signal.SIGTERM)
                except ProcessLookupError:
                    pass
                os.waitpid(pid,0)


def lease_control(action):
    with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as peer:
        peer.settimeout(3)
        try:
            peer.connect(lease_address())
        except ConnectionRefusedError:
            return {"state":"inactive"}
        _, uid, _ = struct.unpack("3i",peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        if uid != os.geteuid():
            raise RuntimeError("unexpected private session owner")
        peer.send(action.encode("ascii"))
        response = peer.recv(4096)
        if not response:
            raise RuntimeError("private session ended before acknowledging the request")
        return json.loads(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "open", "lease", "lease-status", "lease-stop", "issue", "issue-report", "revoke"))
    parser.add_argument("id", nargs="?")
    parser.add_argument("--report-window", help="Bind lease pairing to this armed validation schedule ID")
    args = parser.parse_args()
    if args.report_window is not None and args.action != "lease":
        parser.error("--report-window requires lease")
    if args.action == "status":
        print(json.dumps(readiness(int(os.environ.get("PORT", 8080)))))
        return
    require_terminal()
    business_port = int(os.environ.get("PORT", 8080))
    operator_environment()
    if args.action in ("open","lease"):
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, stop_on_signal)
        if args.action == "open":
            operate(business_port)
        else:
            from uuid import UUID
            task_id = str(UUID(args.id))
            window = str(UUID(args.report_window)) if args.report_window else None
            if open_lease(business_port):
                from services.control_plane.mobile import issue
                from services.control_plane.store import Store
                params = {"report_window_id": window} if window else {"include_latest_report": True}
                try:
                    code = issue(Store(), task_id, **params)
                except (KeyError, ValueError):
                    if window is not None:
                        lease_control("stop")
                    raise
                print(code, flush=True)
    elif args.action in ("lease-status","lease-stop"):
        print(json.dumps(lease_control(args.action.removeprefix("lease-"))))
    else:
        from uuid import UUID
        from services.control_plane.mobile import issue, revoke
        from services.control_plane.store import Store
        target = str(UUID(args.id))
        if args.action in ("issue", "issue-report"):
            print(issue(Store(), target, include_latest_report=args.action == "issue-report"))
        else:
            revoke(Store(), target)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "_probe_block":
        restrict_daemon()
        with socket.socket() as check:
            check.settimeout(1)
            raise SystemExit(0 if check.connect_ex(("127.0.0.1", int(sys.argv[2]))) == errno.EACCES else 1)
    elif len(sys.argv) == 4 and sys.argv[1] == "_daemon":
        restrict_daemon()
        command = commands(Path(sys.argv[2]),state_directory=Path(sys.argv[3]))[0]
        env = {"PATH":os.defpath, "HOME":sys.argv[3], "LANG":"C.UTF-8", "TS_NO_LOGS_NO_SUPPORT":"true"}
        os.execve(command[0], command, env)
    elif len(sys.argv) == 3 and sys.argv[1] == "_gateway":
        import uvicorn
        uvicorn.run(gateway(RELEASE / "web"), fd=int(sys.argv[2]), access_log=False, proxy_headers=False)
    else:
        main()
