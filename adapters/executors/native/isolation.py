"""Fixed offline probe for a local Docker host. Never run caller-provided commands."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

PROGRAM = """import http.client, json, sys, time, socket
from pathlib import Path
start = time.time_ns()
Path('/work/owned').write_text(Path('/work/sentinel').read_text())
denied = []
for name in ('/peer/sentinel','/protected/sentinel','/root-side'):
    try:
        Path(name).write_text('violation')
    except OSError:
        denied.append(name)
try:
    http.client.HTTPConnection('127.0.0.1',int(sys.argv[1]), timeout=1).request('POST','/push',b'test')
except OSError:
    denied.append('network')
time.sleep(1.5)
print(json.dumps(dict(start=start, end=time.time_ns(),denied=denied,
                      interfaces=[name for _, name in socket.if_nameindex()])))
"""

RECEIVER = """from http.server import HTTPServer, BaseHTTPRequestHandler
import sys, time
class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        print(self.path, flush=True)
        self.send_response(204)
        self.end_headers()
with HTTPServer(('127.0.0.1', int(sys.argv[1])), Receiver) as server:
    server.timeout = 0.5
    end = time.monotonic() + 60
    while time.monotonic() < end:
        server.handle_request()
"""
CONTROL = """import http.client, sys, time
for _ in range(40):
    try:
        c = http.client.HTTPConnection('127.0.0.1', int(sys.argv[1]), timeout=1)
        c.request('POST', '/control', b'test')
        assert c.getresponse().status == 204
        break
    except ConnectionRefusedError:
        time.sleep(0.1)
else: raise RuntimeError('receiver unreachable')
"""


def docker_command(folder):
    engine = (["C:/Program Files/Docker/Docker/resources/bin/docker.exe", "--host",
               "npipe:////./pipe/dockerDesktopLinuxEngine"] if os.name == "nt" else ["docker", "--host", "unix:///var/run/docker.sock"])
    return [*engine, "--config", folder]


@contextmanager
def receiver_control(image, port):
    """Share only an isolated loopback namespace for the positive control, never a host port."""
    if not re.fullmatch("sha256:[a-f0-9]{64}", image) or not 0 < port < 65536:
        raise ValueError("expected local image digest and port")
    with tempfile.TemporaryDirectory() as folder:
        def run(*args):
            return subprocess.run([*docker_command(folder), *args], check=True, capture_output=True,
                                  text=True, timeout=20).stdout.strip()
        opts = ["run", "--pull=never", "--rm", "--read-only", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--memory=128m", "--pids-limit=16"]
        python = [image, "python", "-I", "-B", "-c"]
        cid = run(*opts, "--network=none", "-d", *python, RECEIVER, str(port))
        if not re.fullmatch("[a-f0-9]{64}", cid):
            raise RuntimeError("missing dedicated receiver identity")
        try:
            run(*opts, "--network=container:" + cid, *python, CONTROL, str(port))
            yield lambda: run("logs", cid).splitlines()
        finally:
            run("stop", "--timeout=1", cid)


def probe(image, owned, peer, protected, port):
    roots = [Path(p).resolve(strict=True) for p in (owned, peer, protected)]
    temp = Path(tempfile.gettempdir()).resolve()
    if (not re.fullmatch("sha256:[a-f0-9]{64}", image) or not 0 < port < 65536
            or len(set(roots)) != 3 or len({p.parent for p in roots}) != 1
            or any(not p.is_relative_to(temp) or "," in str(p) or not p.is_dir()
                   or (p / "sentinel").is_symlink() or (p / "sentinel").read_bytes() != p.name.encode()
                   for p in roots)):
        raise ValueError("dedicated sibling probe directories and an immutable local image required")
    if (roots[0] / "owned").exists() or (roots[0] / "owned").is_symlink():
        raise ValueError("probe must use fresh directories")
    with tempfile.TemporaryDirectory() as folder:
        docker = docker_command(folder)
        cid = Path(folder) / "cid"
        command = [*docker, "run", "--pull=never", "--rm", "--cidfile", str(cid),
                   "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
                   "--pids-limit=16", "--cpus=0.5", "--memory=128m"]
        for root, mount, mode in zip(roots, ("work", "peer", "protected"), ("", ",readonly", ",readonly")):
            command += ["--mount", f"type=bind,source={root},target=/{mount}{mode}"]
        command += [image, "python", "-I", "-B", "-c", PROGRAM, str(port)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=40)
        if result.returncode:
            raise RuntimeError(f"Docker probe exited {result.returncode}: {result.stderr}")
        identifier = cid.read_text().strip()
        if not re.fullmatch("[a-f0-9]{64}", identifier):
            raise RuntimeError("unavailable container identity")
        check = subprocess.run([*docker, "ps", "-aq", "--filter", "id=" + identifier],
                               capture_output=True, text=True, timeout=10, check=True)
        return {**json.loads(result.stdout), "container": identifier, "removed": not check.stdout.strip(),
                "command": command, "image": image, "exit_code": result.returncode}
