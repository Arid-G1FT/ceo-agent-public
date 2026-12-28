"""Stage a new local store, serve a paired release or check a running installation."""
import argparse
from contextlib import ExitStack, closing
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import UUID

from services.control_plane.local_workbench import INSTANCE, identify, install
from services.control_plane.owner_return import ExistingOwnerStore
from services.control_plane.planning.engineering import adopt
from services.control_plane.store import Store

ROOT = Path(__file__).resolve().parents[1]


def stage(base, registration, output, project):
    """Build privately, then atomically publish without replacing an existing file."""
    if os.path.lexists(output):
        raise FileExistsError(output)
    with TemporaryDirectory(prefix=".ceo-stage-", dir=output.parent) as directory:
        candidate = Path(directory) / "candidate.db"
        candidate.touch(mode=0o600, exist_ok=False)
        report = _prepare_store(base, registration, candidate, project)
        if any(entry != candidate for entry in candidate.parent.iterdir()):
            raise RuntimeError("staged database has unresolved sidecar files")
        # Never associate a new database with existing SQLite state at the requested name.
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = output.with_name(output.name + suffix)
            if os.path.lexists(sidecar):
                raise FileExistsError(sidecar)
        # Publish a closed, complete database. Both operations refuse an existing
        # destination, including one created during preparation. POSIX rename would replace it.
        if os.name == "nt":
            os.rename(candidate, output)
        else:
            os.link(candidate, output)
    return report


def _prepare_store(base, registration, candidate, project):
    from services.control_plane.system_ops import snapshot_records, verify_references
    with closing(sqlite3.connect(base.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as source:
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        if source.execute("SELECT 1 FROM attempts WHERE json_extract(data,'$.status') IN "
                          "('RUNNING','PENDING','SUSPENDED') LIMIT 1").fetchone() or source.execute(
                "SELECT 1 FROM planning_cases WHERE json_extract(data,'$.pending') IS NOT NULL LIMIT 1").fetchone():
            raise RuntimeError("local work in flight")
        with closing(sqlite3.connect(candidate)) as copy:
            source.backup(copy)
            verify_references(snapshot_records(copy))
    db = Store(candidate)
    report = adopt(db, registration, project)
    with db.connect() as conn:
        verify_references(snapshot_records(conn))
    return {"instance": identify(db), "project": project, "stage": report["stage"]}


def verify_release(root, build):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-C", str(root), *args],
                                       text=True, encoding="utf-8").strip()

    if (Path(git("rev-parse", "--show-toplevel")).resolve() != root.resolve()
            or git("rev-parse", "HEAD") != build or git("status", "--porcelain", "--untracked-files=normal")):
        raise RuntimeError("wrong backend revision or dirty release")
    dist = root / "apps/web/dist"
    html = (dist / "index.html").read_text(encoding="utf-8")
    entries = re.findall(r'<script\b[^>]*\bsrc="/assets/(index-[\w-]+\.js)"', html)
    if len(entries) != 1 or build not in (dist / "assets" / entries[0]).read_text(encoding="utf-8"):
        raise RuntimeError("rebuild the workbench with the release VITE_KERNEL_BUILD")
    return dist


def validate_streams(reader, writer):
    if not all(stat.S_ISFIFO(os.fstat(s.fileno()).st_mode) for s in (reader, writer)):
        raise RuntimeError("native coordination requires private input and output pipes")


def _validated(db, instance, build, project):
    dist = verify_release(ROOT, build)
    path = db.resolve(strict=True)
    existing = ExistingOwnerStore(path)
    if existing.get("settings", INSTANCE)["instance"] != instance or not existing.get("projects", project):
        raise RuntimeError("wrong database")
    return dist, path


def _desktop(path, native_sha):
    from services.control_plane.codex_session import Desktop
    directory = path.parent / "codex-local"
    if directory.resolve() != directory or directory.is_symlink():
        raise RuntimeError("invalid native location")
    directory.mkdir(exist_ok=True)
    desktop = Desktop(os.environ["CODEX_APP_RUNTIME_CLI_PATH"], native_sha, directory)
    desktop.check()
    return desktop


def bind_pair(stack, ports):
    """Keep both loopback bindings in the supervisor during a managed restart."""
    sockets = []
    for port in ports:
        sock = stack.enter_context(socket.socket())
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", port))
        sockets.append(sock)
    return sockets


def supervised(db, instance, build, project, ports, consent_sha, native_sha, baseline):
    from scripts.desktop_service import supervise
    from services.control_plane.native_broker import Bank
    if not native_sha:
        raise RuntimeError("supervision requires the pinned native client")
    validate_streams(sys.stdin, sys.stdout)
    _, path = _validated(db, instance, build, project)
    bank = Bank(_desktop(path, native_sha))
    with ExitStack() as stack:
        listeners = bind_pair(stack, ports)
        args = (path, instance, build, project, ports, consent_sha, native_sha, baseline, listeners)
        reader = open(sys.stdin.fileno(), "rb", buffering=0, closefd=False)
        supervise(bank, serve, args, reader, sys.stdout.buffer)


def serve(db, instance, build, project, ports, consent_sha=None, native_sha=None, baseline=None,
          listeners=None, managed=None):
    dist, path = _validated(db, instance, build, project)
    from services.control_plane.dsh_cold_handoff import normal_writer
    with normal_writer(path, instance, build, project):
        return _serve_validated(path, dist, build, instance, project, ports, consent_sha, native_sha, baseline, listeners, managed)


def serve_retained_implementation(db, instance, build, project, ports, *, bank, consent_sha, baseline=None, local_return=None):
    """First-party installer only: ordinary endpoint, retained live SDK processes. No CLI identity impersonation."""
    from services.control_plane import dsh_cold_handoff, local_workbench, native_implementation_generation, windows_consent
    from services.control_plane.store import Store
    dist,path=_validated(db,instance,build,project)
    if not windows_consent.available(path,consent_sha):
        raise RuntimeError("pinned Windows owner route unavailable")
    with dsh_cold_handoff.normal_writer(path,instance,build,project):
        local_workbench.RUNNING_BUILD=build
        team=native_implementation_generation.candidate(Store(path),pid=project,instance=instance,build=build,
                                                          bank=bank,baseline=baseline)
        return _serve_validated(path,dist,build,instance,project,ports,consent_sha,None,baseline,
                                local_return.sockets if local_return else None,None,retained=team,local_return=local_return)


def _serve_validated(path, dist, build, instance, project, ports, consent_sha, native_sha, baseline, listeners, managed,
                     *, retained=None, local_return=None, initial=None, initial_gate=None, initial_closed=None, initial_runtime=None):
    import uvicorn
    from services.control_plane import local_workbench
    local_workbench.RUNNING_BUILD = build
    os.environ.update(CEO_AGENT_DB=str(path), CEO_AGENT_DB_BACKEND="sqlite")
    from services.control_plane.main import create_app
    app = create_app(owner_runtime_binding=initial_runtime) if initial is not None else create_app()
    if retained and (managed or native_sha):raise RuntimeError('conflicting native installation')
    if initial is not None:
        from services.control_plane import native_admission
        if (retained or managed or native_sha or local_return or not listeners or initial_gate is None or initial_closed is None or initial_runtime is None
                or initial.pid!=project or initial.instance!=instance or initial.build!=build
                or initial.mode!="INITIAL" or native_admission.controller_driver(initial) is not native_admission.DSH):
            raise RuntimeError("incompatible first-party initial host composition")
    native = initial or retained
    if native or native_sha:
        from services.control_plane import native_planning
    if native_sha:
        from services.control_plane import native_planning
        from services.control_plane.native_team import Controller
        if not managed:
            validate_streams(sys.stdin, sys.stdout)
        desktop = _desktop(path, native_sha)
        native = Controller(desktop, project, build, instance, os.environ["CODEX_THREAD_ID"], baseline)
        if managed:
            from scripts import desktop_service
            desktop_service.attach(native, managed)
    install(app, dist, build, instance, consent_sha, native)
    app.state.chat_consent_sha = consent_sha
    # Acquire both endpoints before any scheduler or recovery runs. No automatic port hops.
    with ExitStack() as stack:
        if native:
            stack.callback(native.close)
        sockets = listeners if managed or local_return or initial else bind_pair(stack, ports)
        # Uvicorn cannot infer our external supervisor. On Windows a retained
        # listening socket cannot be attached to the next child's new IOCP.
        loop = "asyncio:SelectorEventLoop" if managed and os.name == "nt" else "auto"
        server = uvicorn.Server(uvicorn.Config(app, loop=loop, proxy_headers=False, access_log=False,
                                               timeout_graceful_shutdown=5 if managed else None))
        if initial:
            from fastapi.responses import JSONResponse
            from scripts.dsh_greenfield_service import advance
            from services.control_plane.dsh_cold_scope import identity
            original_file=identity(path)
            @app.middleware("http")
            async def require_original_launch(request, call_next):
                if request.method not in ("GET","HEAD") and (not initial_gate.is_set() or identity(path)!=original_file):
                    return JSONResponse({"detail":"Awaiting original desktop startup witness"},status_code=503)
                return await call_next(request)
            def drive_initial():
                while not server.should_exit:
                    if initial_gate.wait(.25):
                        advance(initial,server,initial_gate.is_set);return
            Thread(target=drive_initial,daemon=True).start()
            def watch_parent():
                initial_closed.wait(); server.should_exit=True
            Thread(target=watch_parent,daemon=True).start()
        if local_return:
            if not retained or managed:raise RuntimeError("invalid ordinary continuation source")
            stack.enter_context(local_return.live(server,sockets))
        if managed:
            from fastapi.responses import JSONResponse
            verified = Event()

            @app.middleware("http")
            async def require_ready_pair(request, call_next):
                # A new question or order during failed startup would invalidate
                # the quiescent checkpoint needed for a controlled retry.
                if request.method not in ("GET", "HEAD") and not verified.is_set():
                    return JSONResponse({"detail": desktop_service.UNAVAILABLE["reason"]}, status_code=503)
                return await call_next(request)

            def pair_ready():
                try:
                    for sock in sockets:
                        _identity(_reader(sock.getsockname()[1]), instance, build)
                except (OSError, http.client.HTTPException, RuntimeError, ValueError):
                    return False
                verified.set()
                return True

            Thread(target=desktop_service.coordinate, args=(native, managed, server, pair_ready), daemon=True).start()
        elif retained:
            # The first-party installer keeps the four genuine private channels. No stdin command surface.
            def await_implementation():
                import time
                from services.control_plane.native_implementation_generation import advance_authorized
                from services.control_plane.store import Store
                store=Store(path)
                while not server.should_exit:
                    state=store.get('planning_cases',project)
                    if state.get('revoked'):return
                    if state['stage']=='ACTIVE' and state['engineering'].get('implementation_generation'):
                        try:advance_authorized(store,retained,while_open=lambda:not server.should_exit)
                        except Exception:return  # record the durable stop rather than guessing or retrying
                        return
                    time.sleep(.75)
            Thread(target=await_implementation,daemon=True).start()
        elif native and not initial:
            reader = open(sys.stdin.fileno(), "rb", buffering=0, closefd=False)
            Thread(target=native_planning.serve, args=(native, reader, sys.stdout.buffer), daemon=True).start()
        server.run(sockets=sockets)


def _reader(port):
    def read(path, mime="application/json", *, stream=False):
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("GET", path, headers={"Accept": mime, "X-Workbench-View": "read"})
            with conn.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() != mime:
                    raise RuntimeError(f"wrong endpoint or response at {path}: {response.status}")
                if stream:
                    if not response.readline().startswith(b"id: ") or response.readline() != b"event: snapshot\n":
                        raise RuntimeError("missing stream snapshot")
                    line = response.readline()
                    if not line.startswith(b"data: "):
                        raise RuntimeError("malformed stream")
                    return json.loads(line[6:])
                if mime == "text/html":
                    return response.read().decode()
                return json.load(response)

    return read


def _identity(read, instance, build):
    identity = read("/api/v1/workbench/ready")
    if not isinstance(identity, dict) or (identity.get("service"), identity.get("instance"), identity.get("build")) != (
            "ceo-agent-kernel", instance, build):
        raise RuntimeError("unexpected release or database")
    return identity


def probe(port, instance, build, project):
    read = _reader(port)
    identity = _identity(read, instance, build)
    if (build + "/" + instance not in read("/workspace/display", "text/html") or read("/health").get("status") != "ok"
            or project not in {p["project_id"] for p in read("/api/v1/projects")}):
        raise RuntimeError("project or application missing")
    route = "/api/v1/projects/" + project
    if (read(route)["project_id"] != project or not isinstance(read(route + "/tasks"), list)
            or not isinstance(read("/api/v1/decisions?project_id=" + project), list)
            or "provider_status" not in read("/api/v2/coordinator/status")):
        raise RuntimeError("invalid Kernel response")
    history = read(route + "/events")
    snapshot = read(route + "/events/stream?after=" + str(history["latest_cursor"]),
                    "text/event-stream", stream=True)
    if snapshot.get("project_id") != project or snapshot["latest_cursor"] < history["latest_cursor"]:
        raise RuntimeError("wrong stream")
    return dict(identity, port=port, project=project, stream="snapshot", cursor=snapshot["latest_cursor"])


def desktop(argv):
    """The authenticating desktop retains the private pipes, never an HTTP bearer or owner token."""
    if not sys.stdin.isatty() or not os.environ.get("CODEX_THREAD_ID") or "--native-sha256" not in argv:
        raise RuntimeError("a native desktop launch with its pinned client is required")
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--service-log", type=Path, required=True)
    args, rest = parser.parse_known_args(argv)
    with args.service_log.open("xb") as log:
        child = subprocess.Popen([sys.executable, "-B", "-u", "-m", "scripts.local_kernel", "serve", *rest],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=ROOT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(json.dumps({"launcher_pid": child.pid}), flush=True)
    try:
        for line in sys.stdin:
            if line.strip() == "detach":
                break
            child.stdin.write(line.encode("utf-8"))
            child.stdin.flush()
            result = child.stdout.readline()
            if not result:
                raise RuntimeError("desktop service channel closed")
            print(result.decode("utf-8").strip(), flush=True)
    finally:
        # Ending this conversation disables acting on its behalf. The workbench stays available.
        child.stdin.close()
        child.stdout.close()


def main():
    if sys.argv[1:2] == ["desktop"]:
        return desktop(sys.argv[2:])
    commands = argparse.ArgumentParser()
    actions = commands.add_subparsers(dest="action", required=True)
    cold = actions.add_parser("cold-status", help="Read-only status of one original dedicated recovery (no control or spend)")
    cold.add_argument("--project",type=UUID,required=True)
    cold.add_argument("--db",type=Path,required=True)
    dsh = actions.add_parser("init-dsh",help="Start a new first-party Windows DSH project using an enrolled desktop profile; never import an old case")
    dsh.add_argument("--directory",type=Path,required=True)
    dsh.add_argument("--goal",required=True)
    dsh.add_argument("--scope",required=True)
    dsh.add_argument("--brief",type=Path,required=True,help="Owner's local planning brief; no model credentials or native identities")
    dsh.add_argument("--enrollment",type=UUID,required=True)
    dsh.add_argument("--build",required=True)
    dsh.add_argument("--ports",type=int,nargs=2,required=True)
    first = actions.add_parser("init", help="Initialize a new local instance and register its first real project (no authority)")
    first.add_argument("--directory", type=Path, required=True)
    first.add_argument("--goal", required=True)
    first.add_argument("--build", required=True)
    prepare = actions.add_parser("stage")
    for name in ("base", "registration", "output"):
        prepare.add_argument("--" + name, type=Path, required=True)
    prepare.add_argument("--project", type=UUID, required=True)
    for action in ("serve", "probe"):
        sub = actions.add_parser(action)
        sub.add_argument("--project", type=UUID, required=True)
        sub.add_argument("--instance", type=UUID, required=True)
        sub.add_argument("--build", required=True)
        sub.add_argument("--ports", type=int, nargs=2, default=[7100, 8000])
        if action == "serve":
            sub.add_argument("--db", type=Path, required=True)
            sub.add_argument("--consent-sha256")
            sub.add_argument("--native-sha256")
            sub.add_argument("--supervised", action="store_true", help="Retain live Codex seats during a service restart")
            sub.add_argument("--baseline", help="Registered source location only, never opened at launch")
    args = commands.parse_args()
    if args.action == "init-dsh":
        from scripts.dsh_greenfield_launch import launch_new,MAX_FRAME
        with args.brief.open("rb") as f: data=f.read(MAX_FRAME)
        if len(data)>=MAX_FRAME:dsh.error("brief too large")
        return launch_new(args.directory,goal=args.goal,scope=args.scope,brief=json.loads(data),
                          enrollment=str(args.enrollment),build=args.build,ports=args.ports,
                          on_ready=lambda row: print(json.dumps({"project":row["project"],"url":row["url"],
                                                                "authority":"NONE"}),flush=True))
    if args.action == "cold-status":
        from services.control_plane.dsh_cold_status import inspect
        print(json.dumps(inspect(args.db,str(args.project))))
        return
    if args.action == "init":
        from scripts.local_first_run import first_instance
        from fastapi import HTTPException
        try:
            verify_release(ROOT, args.build)
            receipt = first_instance(args.directory, args.goal)
        except (OSError, RuntimeError, ValueError, HTTPException) as error:
            first.error(f"first-run initialization refused: {error}")
        print(json.dumps({**receipt, "build": args.build}))
        return
    pid = str(args.project)
    if args.action == "stage":
        print(json.dumps(stage(args.base, args.registration, args.output, pid)))
    elif args.action == "serve":
        launch = supervised if args.supervised else serve
        launch(args.db, str(args.instance), args.build, pid, args.ports, args.consent_sha256, args.native_sha256,
               args.baseline)
    else:
        for port in args.ports:
            print(json.dumps(probe(port, str(args.instance), args.build, pid)))


if __name__ == "__main__":
    main()
