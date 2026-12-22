"""Exercise the Linux lease through a real loopback SSH channel and PTY using synthetic services only."""
import asyncio
from contextlib import contextmanager
import ctypes
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import pty
import signal
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/cloud-business"))
import private_mobile as mobile


def fixture_process(kind, directory, port):
    (directory/(kind+".pid")).write_text(str(os.getpid()))
    if kind == "api":
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/mobile" else 404)
                self.end_headers()
                self.wfile.write(b"isolated synthetic phone")
            def log_message(self, *_):
                pass
        HTTPServer(("127.0.0.1",port),Handler).serve_forever()
    signal.pause()


def phone(port):
    con = HTTPConnection("127.0.0.1",port,timeout=.3)
    try:
        con.request("GET","/mobile")
        response = con.getresponse()
        return response.status == 200 and response.read() == b"isolated synthetic phone"
    except OSError:
        return False
    finally:
        con.close()


def configure(directory, port, seconds):
    script = str(Path(__file__).resolve())
    def argv(kind):
        return [sys.executable,"-B",script,kind,str(directory),str(port)]
    quiet = dict(stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    @contextmanager
    def stack(_business_port,*,ram_state):
        assert ram_state
        (directory/"supervisor.pid").write_text(str(os.getpid()))
        with mobile.running(argv("api"),**quiet) as api, mobile.running(argv("node"),**quiet) as node:
            deadline = time.monotonic()+6
            while not phone(port):
                if time.monotonic() > deadline or api.poll() is not None:
                    raise RuntimeError("fixture listener failed")
                time.sleep(.05)
            yield directory, api, node
    mobile.mobile_stack = stack
    login = [sys.executable,"-c","import sys; assert sys.stdin.isatty() and sys.stdout.isatty(); print('fixture login')"]
    mobile.commands = lambda path:(argv("node"),login,argv("serve"))
    mobile.configured_url = lambda _:("https://fixture.invalid/mobile" if (directory/"serve.pid").is_file() else None)
    mobile.lease_address = lambda:"\0ceo-fixture-"+directory.name
    mobile.LEASE_SECONDS = seconds


def reaped(pid):
    try:
        done, _ = os.waitpid(pid,os.WNOHANG)
        if done:
            return True
    except ChildProcessError:
        pass
    return not Path(f"/proc/{pid}").exists()


async def until(check, timeout=10):
    deadline = time.monotonic()+timeout
    while not check():
        if time.monotonic()>deadline:
            raise RuntimeError("fixture wait expired: "+check.__name__)
        await asyncio.sleep(.04)


async def run_case(case, directory):
    import asyncssh
    loop = asyncio.get_running_loop()
    with socket.socket() as available:
        available.bind(("127.0.0.1",0))
        port = available.getsockname()[1]
    seconds = 7 if case == "expiry" else 40
    configure(directory,port,seconds)
    owners = []
    class Session(asyncssh.SSHServerSession):
        def connection_made(self,chan):
            self.chan = chan
            self.fd = None
        def pty_requested(self,*_):
            return True
        def shell_requested(self):
            return True
        def session_started(self):
            pid, self.fd = pty.fork()
            if pid == 0:
                os.closerange(3,65536)
                try:
                    mobile.require_terminal()
                    mobile.open_lease(8080)
                    # The foreground SSH session remains until the client disconnects.
                    signal.pause()
                except BaseException:
                    os._exit(1)
                os._exit(0)
            owners.append(pid)
            def output():
                try:
                    block = os.read(self.fd,4096)
                except OSError:
                    block = b""
                if block:
                    self.chan.write(block.decode("ascii"))
                else:
                    self.chan.close()
            loop.add_reader(self.fd,output)
        def data_received(self,data,datatype):
            os.write(self.fd,data.encode("ascii"))
        def connection_lost(self,exc):
            if self.fd is not None:
                loop.remove_reader(self.fd)
                os.close(self.fd)
                self.fd = None
    class Server(asyncssh.SSHServer):
        def begin_auth(self,username):
            return False  # Ephemeral loopback fixture only accepts its hardcoded exercise.
        def session_requested(self):
            return Session()
    key = asyncssh.generate_private_key("ssh-ed25519")
    service = await asyncssh.create_server(Server,"127.0.0.1",0,server_host_keys=[key],config=None)
    client = None
    try:
        client = await asyncssh.connect("127.0.0.1",port=service.get_port(),username="fixture",
            known_hosts=([key.convert_to_public()],[],[]),client_keys=[],agent_path=None,config=None)
        writer, reader, _ = await client.open_session(term_type="vt100")
        await asyncio.wait_for(reader.readuntil("up to two hours: "),10)
        if case != "disconnect_before_consent":
            writer.write("2H\n")
            await asyncio.wait_for(reader.readuntil("https://fixture.invalid/mobile"),5)
        client.abort()
        await client.wait_closed()
        await until(lambda:owners and reaped(owners[0]))
        if case != "disconnect_before_consent":
            status = mobile.lease_control("status")
            reachable = phone(port)
            assert status["state"] == "active" and reachable, (case,status,reachable,
                    {p.name:not reaped(int(p.read_text())) for p in directory.glob("*.pid")})
            try:
                mobile.open_lease(8080)
            except RuntimeError as exc:
                assert "already exists" in str(exc)
            else:
                raise AssertionError("second lease accepted")
            if case == "manual_stop":
                assert mobile.lease_control("stop")["state"] == "stopping"
            elif case == "supervisor_loss":
                os.kill(int((directory/"supervisor.pid").read_text()), signal.SIGKILL)
        def released():
            paths = list(directory.glob("*.pid"))
            return paths and all(reaped(int(p.read_text())) for p in paths) and not phone(port)
        await until(released)
        assert mobile.lease_control("status")["state"] == "inactive"
        print(json.dumps({"case":case,"ssh_disconnected":True,"foreground_exited":True,
            "http_after_disconnect":case!="disconnect_before_consent","fixture_processes_released":len(list(directory.glob("*.pid"))),
            "retention_seconds_in_fixture":seconds,"production_limit_seconds":7200,"scope":"synthetic local Linux SSH, PTY and HTTP",
            "review_note":"未经人工抽验"},ensure_ascii=False),flush=True)
    finally:
        if client is not None:
            client.abort()
        service.close()
        await service.wait_closed()
        for f in directory.glob("*.pid"):
            pid = int(f.read_text())
            if not reaped(pid):
                try:
                    os.kill(pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass


async def main():
    # Reap adopted descendants and verify every dedicated fixture process really disappeared.
    assert ctypes.CDLL(None).prctl(36,1,0,0,0) == 0
    case_root = ROOT/".tools/mobile-lease-linux"
    sys.path.insert(0,str(case_root/"ssh"))
    for case in ("disconnect_before_consent","expiry","manual_stop","supervisor_loss"):
        with tempfile.TemporaryDirectory(prefix="lease-fixture-",dir=case_root) as temp:
            await run_case(case,Path(temp))


if __name__ == "__main__":
    if sys.argv[1:]:
        fixture_process(sys.argv[1],Path(sys.argv[2]),int(sys.argv[3]))
    else:
        asyncio.run(main())
