"""HTTP client transport on a caller-owned authenticated operator exchange, with no retry."""
from base64 import b64encode
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import shlex
import subprocess
from threading import Event, Lock, Thread
from time import monotonic
from uuid import UUID

import httpx2 as httpx

from packages.contracts.deerflow_channel import MAX_FRAME, decode_line, encode_line, handshake, response_body, validate_request


# This trusted first stage is sent by the host, not loaded from /tmp. The entry
# digest must come from the host's verified release artifact, never the peer.
_ENTRY_BOOTSTRAP = """import hashlib, os, stat, sys
try:
    name, expected_hash, scope, nonce = sys.argv[1:]
    if os.getresuid() != (0, 0, 0) or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise ValueError('launcher isolation')
    expected_dir = '/app' if name == 'ceo-railway-kernel' else '/tmp/' + name
    current = os.open('/app' if name == 'ceo-railway-kernel' else '/proc/1/cwd',
                      os.O_RDONLY | os.O_DIRECTORY)
    try:
        info = os.fstat(current)
        if (os.readlink('/proc/self/fd/' + str(current)) != expected_dir
                or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o755):
            raise ValueError('current release binding')
        entry = os.open('deerflow_stdio.py', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
        with os.fdopen(entry, 'rb') as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or info.st_mode & 0o022 or not 0 < info.st_size <= 65536):
                raise ValueError('unsafe entry')
            raw = source.read(65537)
            if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != expected_hash:
                raise ValueError('entry digest')
    finally:
        os.close(current)
    filename = expected_dir + '/deerflow_stdio.py'
    sys.argv = [filename, scope, nonce]
    exec(compile(raw, filename, 'exec'), {'__name__': '__main__', '__file__': filename})
except Exception:
    os.write(2, b'DeerFlow entry admission refused.\\n')
    sys.exit(1)
"""


class SSHExchange:
    """Own one authenticated non-PTY process. Failure closes it; no reconnect/replay."""

    def __init__(self, *, instance_id, identity_file, release_name, release_sha256, entry_sha256,
                 scope_id, scope_sha256, timeout=900):
        if (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 900
                or type(release_name) is not str or (release_name != "ceo-railway-kernel"
                    and re.fullmatch(r"ceo-release-[A-Za-z0-9_-]{8,64}", release_name) is None)
                or type(entry_sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", entry_sha256) is None
                or not Path(identity_file).is_absolute()):
            raise ValueError("Invalid operator SSH configuration")
        for value in (instance_id, scope_id):
            if type(value) is not str or str(UUID(value)) != value:
                raise ValueError("Invalid operator SSH identity")
        nonce = secrets.token_hex(16)
        hello = handshake(nonce, release_sha256, scope_sha256)
        self.deadline = monotonic() + timeout
        self.closed = Event()
        self.stderr_overflow = Event()
        self.lock = Lock()
        self.sequence = 0
        self.io_thread = None
        self.stderr_thread = None
        command = shlex.join(["exec", "/usr/local/bin/python", "-I", "-B", "-c", _ENTRY_BOOTSTRAP,
                              release_name, entry_sha256, scope_id, nonce])
        argv = ["C:/Windows/System32/OpenSSH/ssh.exe", "-F", "none", "-T", "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
                "-i", str(identity_file), instance_id + "@ssh.railway.com", command]
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, shell=False, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            self.stderr_thread = Thread(target=self._drain_stderr, daemon=True)
            self.stderr_thread.start()
            if self._transfer(None) != hello:
                raise ValueError("Operator handshake did not match the approved release and scope")
        except BaseException:
            self.close()
            raise

    def _drain_stderr(self):
        total = 0
        try:
            while True:
                part = self.process.stderr.read1(4096)
                if not part:
                    return
                total += len(part)
                if total > 65536:
                    self.stderr_overflow.set()
                    self.process.kill()
                    return
        except (OSError, ValueError):
            return

    def _transfer(self, raw):
        if self.closed.is_set() or self.stderr_overflow.is_set() or self.process.poll() is not None:
            raise OSError("Operator SSH session is closed; reconcile before retry")
        result = Queue(maxsize=1)
        def operate():
            try:
                if raw is not None:
                    self.process.stdin.write(raw)
                    self.process.stdin.flush()
                line = self.process.stdout.readline(MAX_FRAME + 2)
                result.put((line, None))
            except BaseException as error:
                result.put((None, error))
        remaining = min(30, self.deadline - monotonic())
        if remaining <= 0:
            raise TimeoutError("Operator SSH deadline elapsed")
        self.io_thread = Thread(target=operate, daemon=True)
        self.io_thread.start()
        try:
            line, error = result.get(timeout=remaining)
        except Empty:
            raise TimeoutError("Operator SSH exchange exceeded its deadline") from None
        if self.closed.is_set() or self.stderr_overflow.is_set() or error is not None or not line:
            raise OSError("Operator SSH exchange failed; reconcile before retry") from None
        if monotonic() > self.deadline:
            raise TimeoutError("Operator SSH deadline elapsed")
        return decode_line(line)

    def __call__(self, frame):
        with self.lock:
            if self.closed.is_set():
                raise OSError("Operator SSH session is closed; reconcile before retry")
            try:
                validate_request(frame, self.sequence + 1)
                result = self._transfer(encode_line(frame))
                response_body(result, frame["seq"])
                self.sequence += 1
                return result
            except BaseException:
                self.close()
                raise

    def close(self):
        self.closed.set()
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=3)
        for thread in (self.io_thread, self.stderr_thread):
            if thread is not None:
                thread.join(timeout=0.5)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()


class OperatorTransport(httpx.BaseTransport):
    def __init__(self, exchange):
        self.exchange = exchange
        self.sequence = 0
        self.broken = False
        self.lock = Lock()

    def handle_request(self, request):
        url = request.url
        if (url.scheme != "http" or url.host != "127.0.0.1" or url.port not in (None, 80)
                or url.userinfo or url.query or url.fragment or request.method not in ("GET", "POST")
                or re.fullmatch(rb"/[a-z0-9/-]{1,191}", url.raw_path) is None):
            raise ValueError("Operator transport only accepts canonical loopback Kernel requests")
        body = bytearray()
        for part in request.stream:
            if len(part) > 1024 * 1024 - len(body):
                raise ValueError("Operator request exceeds its bound")
            body.extend(part)
        if request.method == "GET" and body:
            raise ValueError("Operator GET must not carry a body")
        with self.lock:
            if self.broken:
                raise OSError("Operator session is closed; reconcile before retry")
            self.sequence += 1
            frame = {"seq": self.sequence, "method": request.method, "path": url.path,
                     "body_base64": b64encode(body).decode("ascii") if request.method == "POST" else None}
            try:
                result = self.exchange(frame)
                raw = response_body(result, self.sequence)
                return httpx.Response(result["status"], headers={"content-type": result["content_type"]}, content=raw)
            except BaseException:
                self.close()
                raise

    def close(self):
        self.broken = True
        if isinstance(self.exchange, SSHExchange):
            self.exchange.close()
