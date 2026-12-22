"""Optional Phoenix 23 subprocess. Nothing here is imported by the control plane."""
import argparse
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from http.client import HTTPConnection
from importlib.metadata import version
from pathlib import Path

HOST = "127.0.0.1"
PORT = 16006
GRPC = 14317


def _port(value):
    if type(value) is not int or not 1024 <= value <= 65535:
        raise ValueError("invalid local port")
    return value


def configuration(directory, port, grpc):
    if _port(port) == _port(grpc):
        raise ValueError("ports must differ")
    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=True, parents=True)
    marker = directory / ".ceoa-phoenix-23"
    if not marker.exists():
        if any(directory.iterdir()):
            raise ValueError("use an empty directory dedicated to Phoenix")
        marker.touch(exist_ok=False)
    if not marker.is_file() or (directory / ".env").exists():
        raise ValueError("unsafe Phoenix directory")
    root = str(directory)
    return {
        **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL")
           if k in os.environ},
        "HOME": root, "USERPROFILE": root, "TEMP": root, "TMP": root, "TMPDIR": root,
        "APPDATA": root, "LOCALAPPDATA": root, "XDG_CACHE_HOME": root, "XDG_CONFIG_HOME": root,
        "PHOENIX_WORKING_DIR": root, "PHOENIX_HOST": HOST,
        "PHOENIX_PORT": str(port), "PHOENIX_GRPC_PORT": str(grpc),
        "PHOENIX_TELEMETRY_ENABLED": "false", "PHOENIX_ALLOW_EXTERNAL_RESOURCES": "false",
        "PHOENIX_ALLOWED_SANDBOX_PROVIDERS": "NONE", "PHOENIX_ENABLE_MCP_SERVER": "false",
        "PHOENIX_DISABLE_AGENT_ASSISTANT": "true", "PHOENIX_ENABLE_PROMETHEUS": "false",
        "PHOENIX_AGENTS_DISABLE_BASH": "true",
        "PHOENIX_LOG_MIGRATIONS": "false", "PHOENIX_LOG_SQL": "false",
        "PHOENIX_DEFAULT_RETENTION_POLICY_DAYS": "14", "DO_NOT_TRACK": "1",
        "PYTHON_DOTENV_DISABLED": "1", "NO_PROXY": HOST,
    }


def guard_network(event, args):
    if event in {"socket.connect", "socket.bind", "socket.sendto"}:
        address = args[1]
        host = address[0] if isinstance(address, tuple) else None
    elif event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        host = args[0]
    else:
        return
    if host != HOST:
        print("CEOA BLOCKED", event, file=sys.stderr, flush=True)
        raise PermissionError("evaluation allows only IPv4 loopback")


def request(port, path, body=None, *, content_type="application/json", method=None, raw=False):
    """No implicit proxy, redirect, cookies, credentials, or non-local address."""
    if not path.startswith("/") or path.startswith("//") or "\r" in path or "\n" in path:
        raise ValueError("invalid API path")
    conn = HTTPConnection(HOST, _port(port), timeout=10)
    try:
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body, allow_nan=False).encode()
        conn.request(method or ("GET" if body is None else "POST"), path, body,
                     headers={"Content-Type": content_type})
        response = conn.getresponse()
        data = response.read()
        if not 200 <= response.status < 300:
            raise RuntimeError(f"Phoenix HTTP {response.status}")
        if raw:
            return data
        return json.loads(data) if data else None
    finally:
        conn.close()


def launch(directory, port=PORT, grpc=GRPC):
    env = configuration(directory, port, grpc)
    return subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", "-u",
                             str(Path(__file__).resolve()), "_serve"],
                            env=env, cwd=directory, stdin=subprocess.DEVNULL)


def _processes(child):
    # On Windows a venv launcher can own the Python process serving both sockets.
    import psutil
    try:
        root = psutil.Process(child.pid)
        return [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


def readiness(child, port, grpc, timeout=90):
    import psutil
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f"Phoenix stopped ({child.returncode})")
        try:
            request(port, "/healthz", raw=True)
            listeners = sorted((c.laddr.ip, c.laddr.port) for proc in _processes(child)
                               for c in proc.net_connections(kind="tcp")
                               if c.status == psutil.CONN_LISTEN)
            if any(ip != HOST for ip, _ in listeners):
                raise RuntimeError("non-local listener")
            if listeners == sorted([(HOST, port), (HOST, grpc)]):
                return {"listeners": listeners, "version": version("arize-phoenix"),
                        "health": "ok", "pid": child.pid}
        except OSError:
            pass
        time.sleep(0.25)
    raise TimeoutError("Phoenix local health/listener check failed")


@contextmanager
def server(directory, port=PORT, grpc=GRPC):
    child = launch(directory, port, grpc)
    try:
        yield readiness(child, port, grpc)
    finally:
        if child.poll() is None:
            import psutil
            for proc in reversed(_processes(child)):
                try:
                    proc.terminate()
                except psutil.NoSuchProcess:
                    pass
        child.wait(timeout=15)


def main():
    if sys.argv[1:] == ["_serve"] and sys.flags.isolated:
        sys.addaudithook(guard_network)
        if version("arize-phoenix") != "23.0.0" or os.environ.get("PHOENIX_HOST") != HOST:
            raise RuntimeError("isolated Phoenix 23.0.0 required")
        from phoenix.server.main import main as serve
        sys.argv[1:] = ["serve"]
        serve()
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["serve", "probe", "health"])
    parser.add_argument("--directory", type=Path, default=Path(".tmp/phoenix23"))
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--grpc", type=int, default=GRPC)
    args = parser.parse_args()
    if args.action == "health":
        request(args.port, "/healthz", raw=True)
        print("healthy")
        return
    with server(args.directory, args.port, args.grpc) as state:
        print(json.dumps(state), flush=True)
        if args.action == "serve":
            try:
                while True:
                    time.sleep(5)
                    request(args.port, "/healthz", raw=True)
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
