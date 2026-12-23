"""Opt-in discovery for a local owner control; a receipt is not approval."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass, asdict
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from uuid import uuid4


OPT_IN = "CEO_AGENT_OWNER_RETURN_RECEIPTS"
TTL = 90
TICK = 20
MAX_RECEIPT = 8192
_log = logging.getLogger("ceo-agent.owner-receipt")


@dataclass(frozen=True)
class Instance:
    instance: str
    pid: int
    started: int
    database: str
    db_device: int
    db_file: int
    planning: str
    local_drafts: str
    dot_root: str | None


def _windows():
    return os.name == "nt"


def _root():
    if not _windows() or not os.environ.get("LOCALAPPDATA"):
        raise ValueError("Windows owner receipt directory unavailable")
    return Path(os.environ["LOCALAPPDATA"]) / "CEO-Agent" / "owner-return-v1"


def _location(root, key):
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("invalid instance identifier")
    return root / key / "instance.dpapi"


def _win_system():
    return Path(os.environ["SYSTEMROOT"]) / "System32"


def _private_dir(directory):
    # Same per-user ACL setup used by the offsite recovery launcher; no receipt is
    # written until inheritance is removed. DPAPI independently protects integrity.
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.parent.resolve() != directory.parent:
        raise ValueError("owner receipt directory must not be redirected")
    directory.mkdir(exist_ok=False)
    system = _win_system()
    data = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"],
                                   creationflags=subprocess.CREATE_NO_WINDOW)
    match = re.search(rb'"(S-1-[0-9-]+)"\s*$', data)
    if not match:
        raise ValueError("Windows owner SID unavailable")
    sid = match[1].decode("ascii")
    subprocess.run([system / "icacls.exe", str(directory), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
                   creationflags=subprocess.CREATE_NO_WINDOW, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def _crypt(data, *, decrypt=False):
    class Blob(ct.Structure):
        _fields_ = [("length", wt.DWORD), ("data", ct.POINTER(ct.c_ubyte))]

    buf = (ct.c_ubyte * len(data)).from_buffer_copy(data)
    entropy = b"CEO-Agent/owner-return-runtime/v1"
    entropy_buf = (ct.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    value, scope, result = Blob(len(data), buf), Blob(len(entropy), entropy_buf), Blob()
    crypt = ct.WinDLL("Crypt32", use_last_error=True)
    free = ct.WinDLL("Kernel32", use_last_error=True).LocalFree
    free.argtypes, free.restype = [ct.c_void_p], ct.c_void_p
    fun = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fun.argtypes = [ct.POINTER(Blob), ct.c_void_p if decrypt else wt.LPCWSTR,
                    ct.POINTER(Blob), ct.c_void_p, ct.c_void_p, wt.DWORD, ct.POINTER(Blob)]
    fun.restype = wt.BOOL
    if not fun(ct.byref(value), None, ct.byref(scope), None, None, 1, ct.byref(result)):
        raise OSError("Windows same-user receipt seal unavailable")
    try:
        return ct.string_at(result.data, result.length)
    finally:
        free(result.data)


def _process_started(pid):
    """Compare a running PID's creation time; does not inspect process environment."""
    krn = ct.WinDLL("Kernel32", use_last_error=True)
    krn.OpenProcess.argtypes, krn.OpenProcess.restype = [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE
    krn.CloseHandle.argtypes, krn.CloseHandle.restype = [wt.HANDLE], wt.BOOL
    krn.WaitForSingleObject.argtypes, krn.WaitForSingleObject.restype = [wt.HANDLE, wt.DWORD], wt.DWORD
    krn.GetProcessTimes.argtypes = [wt.HANDLE, *([ct.POINTER(wt.FILETIME)] * 4)]
    krn.GetProcessTimes.restype = wt.BOOL
    process = krn.OpenProcess(0x101000, False, pid)  # SYNCHRONIZE + QUERY_LIMITED_INFORMATION
    if not process:
        return None
    try:
        if krn.WaitForSingleObject(process, 0) != 0x102:  # WAIT_TIMEOUT: still running
            return None
        started, exited, kernel, user = (wt.FILETIME() for _ in range(4))
        if krn.GetProcessTimes(process, ct.byref(started), ct.byref(exited), ct.byref(kernel), ct.byref(user)):
            return (started.dwHighDateTime << 32) | started.dwLowDateTime
    finally:
        krn.CloseHandle(process)


def _read_file(path):
    if path.resolve(strict=True) != path:
        raise ValueError("redirected owner receipt")
    with path.open("rb") as handle:
        data = handle.read(MAX_RECEIPT + 1)
    if len(data) > MAX_RECEIPT:
        raise ValueError("owner receipt too large")
    return data


def load(key):
    """Return only a live, same-user, exact-database receipt."""
    path = _location(_root(), key)
    response = json.loads(_crypt(_read_file(path), decrypt=True))
    if not isinstance(response, dict):
        raise ValueError("invalid owner receipt")
    stamp = response.pop("updated")
    item = Instance(**response)
    if (key != item.instance or type(stamp) not in (int, float) or not 0 <= time.time() - stamp <= TTL
            or type(item.pid) is not int or not 0 < item.pid < 2**32
            or type(item.started) is not int or _process_started(item.pid) != item.started
            or item.planning != "1" or item.local_drafts != "1"
            or (item.dot_root is not None and not isinstance(item.dot_root, str))):
        raise ValueError("owner receipt expired or unverified")
    from services.control_plane.owner_return import windows_interactive_file_owner
    database = Path(item.database)
    if not database.is_absolute() or database.resolve(strict=True) != database or not database.is_file():
        raise ValueError("owner receipt database unavailable")
    stat = database.stat()
    if (stat.st_dev, stat.st_ino) != (item.db_device, item.db_file) or not windows_interactive_file_owner(database):
        raise ValueError("owner receipt database identity changed")
    return item


def active():
    if not _windows():
        return []
    try:
        root = _root()
        if not root.is_dir() or root.resolve(strict=True) != root:
            return []
    except (ValueError, OSError):
        return []
    items = []
    for child in root.iterdir():
        if not re.fullmatch(r"[a-f0-9]{32}", child.name):
            continue
        try:
            items.append(load(child.name))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return items


def _publish(path, item):
    raw = json.dumps({**asdict(item), "updated": time.time()}, ensure_ascii=False, allow_nan=False).encode("utf8")
    encoded = _crypt(raw)
    if len(encoded) > MAX_RECEIPT:
        raise ValueError("owner receipt too large")
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="new-", delete=False) as handle:
            temp = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _begin(*, local):
    if (not local or not _windows() or os.environ.get(OPT_IN) != "1" or os.environ.get("RAILWAY_ENVIRONMENT_ID")
            or os.environ.get("CEO_AGENT_PLANNING") != "1" or os.environ.get("CEO_AGENT_LOCAL_DRAFTS") != "1"):
        return None
    from services.control_plane.owner_return import configured_database, windows_interactive_file_owner
    database = configured_database()
    if not windows_interactive_file_owner(database, interactive=False):
        raise ValueError("Windows owner instance identity unavailable")
    pid = os.getpid()
    started = _process_started(pid)
    if started is None:
        raise ValueError("Windows process identity unavailable")
    key = uuid4().hex
    stat = database.stat()
    item = Instance(key, pid, started, str(database), stat.st_dev, stat.st_ino, "1", "1",
                    os.environ.get("CEO_AGENT_DOT_ROOT") or None)
    path = _location(_root(), key)
    _private_dir(path.parent)
    _publish(path, item)
    return path, item


class _RetainedPublication:
    """Live, process-private ownership of an already published runtime. Not an owner decision."""
    def __init__(self,path,item):
        self.path,self.item=path,item
        self.stopped=threading.Event()

    def current(self):
        from .owner_return import configured_database
        try:
            return (not self.stopped.is_set() and os.environ.get(OPT_IN)=="1"
                    and os.environ.get("CEO_AGENT_PLANNING")=="1" and os.environ.get("CEO_AGENT_LOCAL_DRAFTS")=="1"
                    and os.getpid()==self.item.pid and Path(self.item.database)==configured_database()
                    and self.path==_location(_root(),self.item.instance)
                    and load(self.item.instance)==self.item)
        except (OSError,ValueError,KeyError,TypeError):
            return False


@contextmanager
def retained_publication():
    published=_begin(local=True)
    if published is None:
        raise ValueError("verified local startup runtime unavailable")
    path,item=published; held=_RetainedPublication(path,item)
    def renew():
        while not held.stopped.wait(TICK):
            try:
                if not held.current():break
                _publish(path,item)
            except (OSError,ValueError):break
        held.stopped.set()
    thread=threading.Thread(target=renew,daemon=True)
    thread.start()
    try:
        if not held.current():raise ValueError("original local startup runtime no longer valid")
        yield held
    finally:
        held.stopped.set();thread.join()
        try:path.unlink(missing_ok=True);path.parent.rmdir()
        except OSError:pass


@asynccontextmanager
async def publish_runtime(*, local, retained=None):
    if retained is not None:
        # The original publisher retains refresh/cleanup. Do not create a second
        # identity, disable ordinary discovery, or fall back on failure.
        if not local or type(retained) is not _RetainedPublication or not await asyncio.to_thread(retained.current):
            raise ValueError("original local startup runtime missing")
        yield
        return
    try:
        publish = await asyncio.to_thread(_begin, local=local)
    except (ValueError, OSError, subprocess.SubprocessError):
        _log.warning("Local owner receipt unavailable; no owner discovery was enabled")
        publish = None
    if publish is None:
        yield
        return
    path, item = publish
    stop = asyncio.Event()

    async def refresh():
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=TICK)
            except asyncio.TimeoutError:
                try:
                    if os.environ.get(OPT_IN) != "1" or os.environ.get("CEO_AGENT_PLANNING") != "1" \
                            or os.environ.get("CEO_AGENT_LOCAL_DRAFTS") != "1":
                        break
                    await asyncio.to_thread(_publish, path, item)
                except (OSError, ValueError):
                    _log.warning("Local owner receipt could not be renewed")
                    break

    task = asyncio.create_task(refresh())
    try:
        yield
    finally:
        stop.set()
        await task
        try:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        except OSError:
            pass  # Recovery fails closed by PID and expiry, including abrupt shutdown.
