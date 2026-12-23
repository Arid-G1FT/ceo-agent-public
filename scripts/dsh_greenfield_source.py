"""Trusted first-party desktop launcher support. Observations are never business or spending grants."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

from services.control_plane.dsh_cold_scope import identity, check
from services.control_plane import owner_runtime

ENTRY = "scripts/dsh_greenfield_service.py"


@contextmanager
def pinned_read(path, expected):
    """Keep the original Windows NT file open without FILE_SHARE_WRITE or FILE_SHARE_DELETE."""
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt
    check(os.name == "nt" and re.fullmatch(r"[0-9a-f]{64}", expected), "pinned Windows file required")
    before = identity(path)
    k = c.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = (w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE)
    k.CreateFileW.restype = w.HANDLE
    h = k.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if h is None or h == w.HANDLE(-1).value:
        raise OSError(c.get_last_error(), "cannot pin original file against write or replacement")
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        k.CloseHandle.argtypes = (w.HANDLE,)
        k.CloseHandle(h)
        raise
    with os.fdopen(fd,"rb") as locked:
        def verify():
            s = os.fstat(locked.fileno())
            check(before == (s.st_dev,s.st_ino) == identity(path), "different original file")
            locked.seek(0)
            check(hashlib.file_digest(locked,"sha256").hexdigest() == expected, "installed bytes changed")
        verify()
        yield verify


def entry_sha(root, build):
    check(re.fullmatch(r"[0-9a-f]{40}",build), "full reviewed release required")
    data = subprocess.check_output(["git","--no-replace-objects","-C",str(root),"cat-file","blob",build+":"+ENTRY])
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Birth:
    database: Path
    physical: tuple
    project: str
    instance: str
    build: str
    epoch: str
    ports: tuple


def listeners(proc):
    missing=object()
    reader = getattr(proc, "net_connections", missing)
    if reader is missing:
        reader = proc.connections
    return {(s.laddr.ip,s.laddr.port) for s in reader(kind="inet") if s.status=="LISTEN"}


@dataclass(frozen=True)
class Venv:
    base: Path
    config: Path
    base_sha: str
    config_sha: str


def venv_spec(installation):
    """Only the currently enrolled standard CPython 3.12 Windows redirector. Never search for any descendant."""
    ex=Path(sys.executable).resolve(strict=True)
    info=installation.get("python_venv")
    is_venv=os.name=="nt" and Path(sys.prefix)!=Path(sys.base_prefix)
    if info is None:
        check(not is_venv,"this Windows venv requires independently enrolled base and pyvenv.cfg pins")
        return None
    check(is_venv and sys.implementation.name=="cpython" and sys.version_info[:2]==(3,12)
          and type(info) is dict and set(info)=={"base","base_sha","config_sha"}
          and all(isinstance(info[k],str) and re.fullmatch("[0-9a-f]{64}",info[k]) for k in ("base_sha","config_sha"))
          and ex==Path(sys.prefix)/"Scripts"/"python.exe","unsupported Windows venv layout")
    base=Path(info["base"]);cfg=Path(sys.prefix)/"pyvenv.cfg"
    check(base==Path(sys._base_executable).resolve(strict=True)==Path(sys.base_prefix)/"python.exe"
          and base!=ex, "unverified Windows venv base interpreter")
    # The standard redirector searches Scripts/pyvenv.cfg before its parent.
    # Opt in only to the documented default layout, not an alternate first match.
    check(not os.path.lexists(ex.parent/"pyvenv.cfg"),"alternative Windows redirect configuration")
    for path,sha in ((base,info["base_sha"]),(cfg,info["config_sha"])):
        identity(path)
        with path.open("rb") as f:check(hashlib.file_digest(f,"sha256").hexdigest()==sha,"changed Windows venv source")
    with cfg.open(encoding="utf8") as f:
        raw=f.read(16385);check(len(raw)<=16384,"unexpected Windows venv metadata size")
    homes=[line.partition("=")[2].strip() for line in raw.splitlines() if line.partition("=")[0].strip()=="home"]
    check(len(homes)==1 and Path(homes[0])==base.parent,"Windows venv metadata selects a different base")
    return Venv(base,cfg,info["base_sha"],info["config_sha"])


def verify_child(child, birth, answer, argv, *, interpreter, entry, venv=None):
    """Only an independently parent-created child on a private pipe. Never accepts a PID from a client."""
    import psutil
    from services.control_plane.dsh_cold_desktop import StableProcess
    check(isinstance(answer,dict) and set(answer)=={"epoch","runtime_key"}
          and answer["epoch"]==birth.epoch and child.poll() is None and list(child.args)==argv,
          "not the original live child response")
    receipt = owner_runtime.load(answer["runtime_key"])
    check(receipt.started and Path(receipt.database)==birth.database
          and (receipt.db_device,receipt.db_file)==birth.physical==identity(birth.database), "wrong owner runtime")
    # Popen retains the original Windows process handle. A PID string from the caller is never a launch.
    proc=psutil.Process(child.pid)
    expected_cwd=birth.database.parent/"runtime-data"/"cwd"
    check(proc.cmdline()==argv and Path(proc.exe()).samefile(interpreter) and proc.ppid()==os.getpid()
          and Path(argv[-1]).samefile(entry) and Path(proc.cwd())==expected_cwd,"wrong immediate launch")
    if venv is None:
        check(receipt.pid==child.pid,"different owner process")
    else:
        check(type(venv) is Venv and receipt.pid!=child.pid and not listeners(proc),
              "not the pinned Windows venv redirector")
    live=StableProcess(receipt.pid,receipt.started)
    try:
        owner=psutil.Process(receipt.pid)
        if venv is not None:
            check(owner.ppid()==child.pid and owner.create_time()>=proc.create_time()
                  and Path(owner.exe()).samefile(venv.base) and owner.cmdline()==[str(venv.base),*argv[1:]],
                  "different venv base process, parent or arguments")
        check(Path(owner.cwd())==expected_cwd and listeners(owner)=={("127.0.0.1",p) for p in birth.ports}
              and live.alive() and child.poll() is None,"wrong process, launcher or paired listeners")
        return {"pid":receipt.pid,"created":receipt.started,"launcher_pid":child.pid,
                "launch_layout":"CPYTHON312_WINDOWS_VENV" if venv else "DIRECT",
                "db_file":list(birth.physical),"epoch":birth.epoch,"project":birth.project,
                "instance":birth.instance,"build":birth.build,"ports":list(birth.ports),"authority":"NONE"}
    finally:
        live.close()
