"""Probe the pinned official gateway on a private loopback port with fresh SQLite data."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / ".tools/deerflow-ec3f3d4/backend"


def serve(port_file, *, dedicated=None, writer_policy=None, observe_resources=False):
    import uvicorn

    sys.path.insert(0, str(BACKEND))
    os.environ.pop("CEO_AGENT_DEERFLOW_OUTPUT_POLICY", None)
    writer_binding = None
    resource_observer = None
    if writer_policy:
        import yaml
        sys.path.insert(0, str(ROOT))
        from adapters.executors.deerflow.output_writer import POLICY_ENV, check_writer_profile, thread_outputs
        from packages.contracts.deerflow_context import canonical, digest
        policy = json.loads(writer_policy)
        if (not dedicated or policy["attempt_id"] != dedicated[0]
                or Path(policy["root"]) != thread_outputs(os.environ["DEER_FLOW_HOME"], dedicated[0])
                or set(policy["files"]) != set(dedicated[3])):
            raise ValueError("Dedicated writer binding differs from the approved gateway owner")
        check_writer_profile(yaml.safe_load(Path(os.environ["DEER_FLOW_CONFIG_PATH"]).read_text("utf8")))
        os.environ[POLICY_ENV] = writer_policy
        writer_binding = {key: policy[key] for key in ("attempt_id", "grant_id", "job_id")}
        writer_binding.update(files_sha256=digest(canonical(policy["files"])), input_sha256=dedicated[2])
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        os.environ.update(GATEWAY_HOST="127.0.0.1", GATEWAY_PORT=str(port))
        application = "app.gateway.app:app"
        if dedicated:
            sys.path.insert(0, str(ROOT))
            from app.gateway.app import app
            from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
            if observe_resources:
                from adapters.executors.deerflow.lifecycle_observer import begin_observation
                resource_observer = begin_observation(dedicated[0])
            application = single_attempt_app(app, *dedicated, writer_binding=writer_binding, resource_observer=resource_observer)
        server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1",
                                                port=port, log_level="warning"))

        def shutdown_on_request():
            while not port_file.with_suffix(".stop").exists():
                time.sleep(0.2)
            server.should_exit = True

        Thread(target=shutdown_on_request, daemon=True).start()
        port_file.write_text(str(port), encoding="ascii")
        server.run(sockets=[listener])
        if not server.started:
            raise RuntimeError("official gateway failed during startup")
        if resource_observer:
            proof = {"attempt_id": dedicated[0], "pid": os.getpid(), "lease": resource_observer.read()}
            with port_file.with_suffix(".resources.json").open("x", encoding="utf8") as output:
                json.dump(proof, output)


def get(port, path):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"GET {path} returned {response.status}")
        return json.load(response)
    finally:
        connection.close()


@contextmanager
def gateway(run, iteration, env):
    port_file = run / f"port-{iteration}"
    interpreter = BACKEND / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    command = [str(interpreter), "-X", "utf8", str(Path(__file__).resolve()), "--serve", str(port_file)]
    print(json.dumps({"command": command, "cwd": str(BACKEND)}), flush=True)
    process = subprocess.Popen(command, cwd=BACKEND, env=env, stdin=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 210
        while time.monotonic() < deadline and process.poll() is None:
            try:
                port = int(port_file.read_text(encoding="ascii"))
                health = get(port, "/health")
            except (FileNotFoundError, ValueError, ConnectionError, TimeoutError):
                time.sleep(0.25)
                continue
            assert health == {"status": "healthy", "service": "deer-flow-gateway"}, health
            ready = get(port, "/health/ready")
            print(json.dumps({"iteration": iteration, "pid": process.pid, "port": port,
                              "health": health, "readiness": ready}), flush=True)
            assert ready["database"] == ready["checkpointer"] == "ok", ready
            yield port
            return
        raise RuntimeError(f"official gateway startup failed (exit={process.poll()})")
    finally:
        port_file.with_suffix(".stop").touch(exist_ok=False)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
            raise RuntimeError("probe gateway did not shut down gracefully")
        print(json.dumps({"stopped_pid": process.pid, "exit": process.returncode}), flush=True)
        if process.returncode:
            raise RuntimeError(f"gateway exited with {process.returncode}")


def main():
    sys.path.insert(0, str(ROOT))
    from adapters.executors.deerflow.threads import DeerFlowThreads

    run = Path(tempfile.mkdtemp(prefix="deerflow-probe-", dir=ROOT / ".tools"))
    for directory in ("home", "skills", "tmp", "db"):
        (run / directory).mkdir()
    config = run / "config.yaml"
    config.write_text(json.dumps({
        "config_version": 67, "models": [], "tools": [], "tool_groups": [],
        "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider", "allow_host_bash": False},
        "memory": {"enabled": False, "manager_class": "noop"},
        "skills": {"path": str(run / "skills")}, "database": {"backend": "sqlite", "sqlite_dir": str(run / "db")},
    }), encoding="utf-8")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT")
           if k in os.environ}
    env.update(DEER_FLOW_HOME=str(run / "home"), DEER_FLOW_PROJECT_ROOT=str(run),
               DEER_FLOW_CONFIG_PATH=str(config), PYTHON_DOTENV_DISABLED="1", DEER_FLOW_AUTH_DISABLED="1",
               PYTHONUTF8="1", PYTHONIOENCODING="utf-8", TEMP=str(run / "tmp"), TMP=str(run / "tmp"),
               HOME=str(run / "home"), USERPROFILE=str(run / "home"), APPDATA=str(run / "home"),
               LOCALAPPDATA=str(run / "home"), HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               LANGSMITH_TRACING="false", DO_NOT_TRACK="1")
    attempt = str(uuid4())
    with gateway(run, 1, env) as port:
        client = DeerFlowThreads(port)
        original = client.create(attempt)
        assert client.create(attempt) == original
        print(json.dumps({"create_and_replay": original}), flush=True)
        assert client.resume(attempt) == original
    with gateway(run, 2, env) as port:
        assert DeerFlowThreads(port).resume(attempt) == original
        print(json.dumps({"recovered_after_restart": original}), flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["--serve-dedicated"]:
        tail = sys.argv[6:]
        observe = tail[-1:] == ["--observe-resources"]
        if observe:
            tail = tail[:-1]
        policy = tail[-1] if len(tail) >= 2 and tail[-2] == "--output-policy" else None
        serve(Path(sys.argv[2]), dedicated=(*sys.argv[3:6], tail[:-2] if policy else tail), writer_policy=policy, observe_resources=observe)
    else:
        main()
