"""Real HTTP listeners shared between consecutive spawned desktop processes, without private data."""
from contextlib import ExitStack, closing
import http.client
import json
from multiprocessing import get_context
import os
from types import SimpleNamespace

import pytest


def _paired_worker(sockets, command, channel, database, instance, project, invalid):
    import uvicorn
    from fastapi import FastAPI, Request
    from scripts import desktop_service, local_kernel
    from services.control_plane import main, native_team

    app = FastAPI()
    addresses = [sock.getsockname()[1] for sock in sockets]
    active = {"writes": 0}

    @app.get("/api/v1/workbench/ready")
    def ready(request: Request):
        wrong = invalid and request.url.port == addresses[-1]
        return {"service": "ceo-agent-kernel", "build": "different" if wrong else "build",
                "instance": instance, "pid": os.getpid()}

    @app.get("/finish")
    def finish():
        active["server"].should_exit = True
        return active["writes"]

    @app.post("/change")
    def change():
        active["writes"] += 1
        return {}

    class Server(uvicorn.Server):
        def run(self, *args, **kwargs):
            active["server"] = self
            return super().run(*args, **kwargs)

    # Keep the real server, inherited sockets, spawn and readiness protocol. No owner or model session.
    os.environ["CODEX_THREAD_ID"] = "test"
    os.environ.pop("WEB_CONCURRENCY", None)
    uvicorn.Server = Server
    main.create_app = lambda: app
    # Stub release assets, not the real fixture database checks or the writer fence.
    local_kernel.verify_release = lambda *_: database.parent
    local_kernel._desktop = lambda *args: None
    local_kernel.install = lambda *args: None
    native_team.Controller = lambda *args: SimpleNamespace(close=lambda: None)
    desktop_service.attach = lambda *args: None
    local_kernel.serve(database, instance, "build", project, addresses, native_sha="test",
                       listeners=sockets, managed=(command, channel, None))


def _get(sock, path):
    with closing(http.client.HTTPConnection(*sock.getsockname(), timeout=4)) as conn:
        conn.request("GET", path)
        with conn.getresponse() as response:
            assert response.status == 200
            return json.load(response)


@pytest.mark.parametrize("invalid", [False, True])
def test_real_workbench_pair_across_spawn_and_wrong_second_endpoint(tmp_path, invalid):
    from scripts.local_kernel import bind_pair
    from services.control_plane.local_workbench import identify
    from services.control_plane.native_broker import receive, send
    from services.control_plane.planning.engineering import register
    from services.control_plane.store import Store

    # Both process generations must receive the same already-registered, unprivileged original.
    database = tmp_path / "kernel.sqlite3"
    db = Store(database)
    instance = identify(db)
    project = register(db, key="paired-restart", goal="Exercise local listener continuity")["project_id"]
    before = db.get("planning_cases", project)
    context = get_context("spawn")
    with ExitStack() as stack:
        sockets = bind_pair(stack, [0, 0])
        for _ in range(1 if invalid else 2):
            parent, child = context.Pipe()
            broker, channel = context.Pipe()
            args = sockets, child, channel, database, instance, project, invalid
            process = context.Process(target=_paired_worker, args=args)
            process.start()
            child.close()
            channel.close()
            try:
                assert parent.poll(25)
                assert receive(parent) == {"ready": not invalid}
                if not invalid:
                    for sock in sockets:
                        assert _get(sock, "/api/v1/workbench/ready")["pid"] == process.pid
                else:
                    for packet in ({"op": "next"}, {"op": "restart", "extra": True}, {}):
                        send(parent, json.dumps(packet))
                        assert parent.poll(5) and receive(parent)["error"] == 503
                with closing(http.client.HTTPConnection(*sockets[0].getsockname(), timeout=4)) as conn:
                    conn.request("POST", "/change")
                    with conn.getresponse() as response:
                        assert response.status == (503 if invalid else 200)
                assert _get(sockets[0], "/finish") == (0 if invalid else 1)
                process.join(10)
                assert process.exitcode == 0
            finally:
                parent.close()
                broker.close()
                if process.is_alive():
                    process.terminate()
                    process.join(10)
                process.close()
    assert db.get("planning_cases", project) == before and not db.list("tasks")


def test_legacy_selector_change_is_limited_to_the_supervised_windows_command(tmp_path):
    from pathlib import Path
    import uvicorn.loops.asyncio as source
    from scripts import build_legacy_selector as compat

    original = Path(source.__file__).read_bytes()
    release = "c" * 40  # Synthetic legacy build; not a private release identifier.
    edited = compat.convert("uvicorn/loops/asyncio.py", original, release)
    tree = {}
    exec(compile(edited, "compat-asyncio.py", "exec"), tree)
    factory = tree["asyncio_loop_factory"]
    proactor, selector = object(), object()
    tree["asyncio"] = SimpleNamespace(ProactorEventLoop=proactor, SelectorEventLoop=selector)
    argv = [r"D:\releases\kernel-cccccccccccc\scripts\local_kernel.py", "serve", "--supervised"]
    cli = SimpleNamespace(platform="win32", argv=argv)
    tree["sys"] = cli
    for tail in ([], ["--build"], ["--build", "other"], ["--build=" + release, "--build", "other"]):
        cli.argv = argv + tail
        assert factory() is proactor
    for tail in (["--build", release], ["--build=" + release]):
        cli.argv = argv + tail
        assert factory() is selector
    cli.argv = argv[:2] + ["--build", release]
    assert factory() is proactor
    assert factory(True) is selector
    cli.argv = ["other.py", "serve", "--supervised", "--build", release]
    assert factory() is proactor
    cli.platform = "linux"
    assert factory() is selector
    wrong = tmp_path / "wrong.whl"
    wrong.write_bytes(b"not a release")
    with pytest.raises(ValueError, match="digest"):
        compat.build(wrong, tmp_path, release)
    with pytest.raises(ValueError, match="explicit"):
        compat.build(wrong, tmp_path, "unset")
    assert list(tmp_path.iterdir()) == [wrong]


def _service_status(managed):
    from services.control_plane.native_broker import receive, send
    command, channel, previous = managed
    with command, channel:
        generation = previous or 0
        send(command, {"ready": generation != 1})
        if receive(command).strip() == "restart":
            send(command, {"_replace": generation + 1})
        else:
            send(command, {"result": "final"})


def test_failed_ready_does_not_report_restart_or_discard_the_retry_channel():
    from io import BytesIO
    from scripts.desktop_service import supervise
    from services.control_plane.native_broker import Bank
    sink = BytesIO()
    supervise(Bank(None), _service_status, (), BytesIO(b"restart\nrestart\nnext\n"), sink)
    failed, recovered, last = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert failed["error"] == 503 and "result" not in failed
    assert recovered["result"]["status"] == "RESTARTED"
    assert last["result"] == "final"
