"""Installation-side source evidence: never enumerate arbitrary PIDs or supply Windows Hello for the owner."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
from .dsh_cold_scope import check, identity
from .host_common import fingerprint


@dataclass(frozen=True)
class Pins:
    database: Path
    executable: Path
    executable_sha: str
    script: Path
    script_sha: str
    cwd: Path
    pid: int
    creation: int
    ports: tuple
    project: str
    instance: str
    build: str
    runtime_key: str | None = None


def digest(path):
    p=Path(path)
    check(p.resolve(strict=True)==p, "untrusted installation path")
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()


class StableProcess:
    """A handle opened for observation in advance. Stale process identifiers do not identify the owner."""
    def __init__(self,pid,created):
        import ctypes as c
        from ctypes import wintypes as w
        check(os.name=="nt","Windows local installation required")
        k=self.k=c.WinDLL("kernel32",use_last_error=True)
        k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD];k.OpenProcess.restype=w.HANDLE
        k.CloseHandle.argtypes=[w.HANDLE];k.CloseHandle.restype=w.BOOL
        k.GetProcessTimes.argtypes=[w.HANDLE,*([c.POINTER(w.FILETIME)]*4)];k.GetProcessTimes.restype=w.BOOL
        k.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD];k.WaitForSingleObject.restype=w.DWORD
        self.h=k.OpenProcess(0x101000,False,pid)
        check(self.h,"original process observation unavailable")
        try:
            check(self.stamp(self.h)==created and self.alive(),"process recycled or exited")
        except BaseException:self.close();raise
    def stamp(self,h):
        import ctypes as c
        from ctypes import wintypes as w
        times=[w.FILETIME() for _ in range(4)]
        check(self.k.GetProcessTimes(h,*[c.byref(u) for u in times]),"unobservable process")
        return times[0].dwLowDateTime+(times[0].dwHighDateTime<<32)
    def alive(self):return bool(self.h and self.k.WaitForSingleObject(self.h,0)==0x102)
    def exited(self):return bool(self.h and self.k.WaitForSingleObject(self.h,0)==0)
    def close(self):
        if self.h:self.k.CloseHandle(self.h);self.h=None


def _resource_in_use(path,pid,creation):
    """Windows Restart Manager: read one named file only. Never shut down its consumers."""
    import ctypes as c
    from ctypes import wintypes as w
    class Unique(c.Structure):_fields_=[("pid",w.DWORD),("started",w.FILETIME)]
    class Process(c.Structure):_fields_=[("who",Unique),("app",w.WCHAR*256),("svc",w.WCHAR*64),
        ("kind",c.c_int),("status",w.ULONG),("session",w.DWORD),("restartable",w.BOOL)]
    r=c.WinDLL("rstrtmgr.dll",use_last_error=True)
    r.RmStartSession.argtypes=[c.POINTER(w.DWORD),w.DWORD,w.LPWSTR]
    r.RmRegisterResources.argtypes=[w.DWORD,w.UINT,c.POINTER(w.LPCWSTR),w.UINT,c.c_void_p,w.UINT,c.c_void_p]
    r.RmGetList.argtypes=[w.DWORD,c.POINTER(w.UINT),c.POINTER(w.UINT),c.POINTER(Process),c.POINTER(w.DWORD)]
    r.RmEndSession.argtypes=[w.DWORD]
    for f in (r.RmStartSession,r.RmRegisterResources,r.RmGetList,r.RmEndSession):f.restype=w.DWORD
    token=c.create_unicode_buffer(33);session=w.DWORD()
    if r.RmStartSession(c.byref(session),0,token):return False
    try:
        names=(w.LPCWSTR*1)(str(path))
        if r.RmRegisterResources(session,1,names,0,None,0,None):return False
        needed=w.UINT();count=w.UINT(32);rows=(Process*32)();reasons=w.DWORD()
        if r.RmGetList(session,c.byref(needed),c.byref(count),rows,c.byref(reasons)):return False
        return any(who.who.pid==pid and ((who.who.started.dwHighDateTime<<32)|who.who.started.dwLowDateTime)==creation
                   for who in rows[:count.value])
    finally:r.RmEndSession(session)


def _launch_profile(p, proc):
    """Recognize only the two simple invocations or the exact legacy serve-existing signature."""
    args = proc.cmdline()
    check(digest(p.executable) == p.executable_sha and digest(p.script) == p.script_sha
          and Path(proc.exe()).samefile(p.executable) and Path(proc.cwd()).samefile(p.cwd)
          and args and Path(args[0]).samefile(p.executable), "different isolated launch")
    if re.fullmatch(r"operator-[0-9a-f]{7}\.py", p.script.name):
        check(re.fullmatch(r"[0-9a-f]{40}", p.build)
              and p.script.name == f"operator-{p.build[:7]}.py"
              and len(args) == 8 and args[1:5] == ["-B", "-u", "-X", "utf8"]
              and args[6:] == ["--mode", "serve-existing"]
              and Path(args[0]) == p.executable and Path(args[5]) == p.script, "different isolated launch")
        return "EXTERNAL_SERVE_EXISTING"
    check(len(args) in (2, 3) and (len(args) == 2 or args[1] == "-u")
          and Path(args[-1]).samefile(p.script), "different isolated launch")
    return "SIMPLE"


def _listeners(proc):
    # 5.x has the older name on Process; never use system-wide socket inventory
    # or fall back on access denial, a failed read, or empty modern results.
    missing = object()
    read = getattr(proc, "net_connections", missing)
    if read is missing:
        read = proc.connections
    return {(conn.laddr.ip, conn.laddr.port) for conn in read(kind="inet") if conn.status == "LISTEN"}


class Desktop:
    def __init__(self,pins):
        check(type(pins) is Pins and os.name=="nt" and len(set(pins.ports))==len(pins.ports)==2,
              "local verified isolated installation required")
        self.pins=pins; self.file=None; self.witness=None
        self.proc=StableProcess(pins.pid,pins.creation)
        try:
            self.file=pins.database.open("rb");self.file_id=identity(pins.database)
            self.attestation=self.observe()
        except BaseException:self.close();raise

    def observe(self):
        import psutil
        p=self.pins;h=self.proc;proc=psutil.Process(p.pid)
        check(h.alive() and identity(p.database)==self.file_id and
              (os.fstat(self.file.fileno()).st_dev,os.fstat(self.file.fileno()).st_ino)==self.file_id,
              "original process or database no longer present")
        profile = _launch_profile(p, proc)
        expected={("127.0.0.1",port) for port in p.ports}
        check(_listeners(proc)==expected,"different loopback listeners")
        from http.client import HTTPConnection
        http=HTTPConnection("127.0.0.1",p.ports[0],timeout=2)
        try:
            http.request("GET","/api/v1/workbench/ready");result=http.getresponse();data=result.read(2049)
            check(result.status==200 and len(data)<=2048 and json.loads(data)==dict(
                service="ceo-agent-kernel",build=p.build,instance=p.instance,backend="sqlite"),"different service")
        finally:http.close()
        witness = self.witness
        if p.runtime_key:
            from .owner_runtime import load
            r=load(p.runtime_key)
            check((r.pid,r.started,Path(r.database),r.db_device,r.db_file)==
                  (p.pid,p.creation,p.database,*self.file_id),"different OS owner runtime receipt")
            witness="OS_RUNTIME"
        if witness is None and _resource_in_use(p.database,p.pid,p.creation):
            witness="OS_NAMED_FILE"
        if witness is None and any(Path(item.path)==p.database for item in proc.open_files()):
            witness="OS_OPEN_FILE"
        check(h.alive() and _listeners(proc)==expected, "original process or listeners changed")
        if profile == "EXTERNAL_SERVE_EXISTING":
            # The historical external launcher did not bind the loaded script bytes to
            # its process generation. A current hash (even with a true DB witness) cannot
            # supply that missing fact. No writable registry, browser flag, or approval
            # can retrospectively promote a recognized launch to an attestation.
            check(False, "recognized legacy launch; startup script provenance unavailable"
                  + ("; database witness unavailable" if not witness else ""))
        check(witness, "old process has not been observed using the exact original")
        self.witness = witness
        return fingerprint([p.pid,p.creation,p.executable_sha,p.script_sha,self.file_id,p.project,p.instance,p.build,
                            list(p.ports),p.cwd.as_posix(),self.witness])

    def close(self):
        self.proc.close()
        if self.file is not None:self.file.close()


@contextmanager
def presenter(identity_tuple):
    """Do not present two Windows owner decisions for one physical database."""
    import ctypes as c
    from ctypes import wintypes as w
    check(os.name=="nt","interactive Windows owner required")
    k=c.WinDLL("kernel32",use_last_error=True)
    k.CreateEventW.argtypes=[c.c_void_p,w.BOOL,w.BOOL,w.LPCWSTR];k.CreateEventW.restype=w.HANDLE
    k.CloseHandle.argtypes=[w.HANDLE];k.CloseHandle.restype=w.BOOL
    c.set_last_error(0)
    handle=k.CreateEventW(None,True,False,"Local\\CEO-Dedicated-Recovery-"+fingerprint(identity_tuple));err=c.get_last_error()
    check(handle,"failed to coordinate original owner window")
    try:
        check(err!=183,"another local window is already deciding this scope")
        yield
    finally:k.CloseHandle(handle)
