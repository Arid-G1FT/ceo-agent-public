"""Native local owner control for a held draft. No listener or command payload."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import sys
from threading import local
from uuid import UUID

from fastapi import HTTPException

from services.control_plane import owner_runtime, planning
from services.control_plane.host_common import get, locked, reject_secret
from services.control_plane.store import Store


BACKEND_ERROR = "仅支持已有配置的本机 SQLite 草案库；未创建或切换数据库。"


def configured_database():
    if (os.environ.get("CEO_AGENT_DB_BACKEND", "sqlite") != "sqlite"
            or os.environ.get("CEO_AGENT_DB_EXISTING_ONLY") == "1"):
        raise ValueError(BACKEND_ERROR)
    path = Path(os.environ.get("CEO_AGENT_DB", ""))
    if not path.is_absolute() or not path.is_file():
        raise ValueError(BACKEND_ERROR)
    return path.resolve(strict=True)


def windows_interactive_file_owner(path, *, interactive=True):
    """Do not rely on loopback, Origin, Dot display name, or filename selection."""
    if sys.platform != "win32" or str(path).startswith("\\\\"):
        return False
    import ctypes as ct
    from ctypes import wintypes as wt

    adv = ct.WinDLL("Advapi32", use_last_error=True)
    krn = ct.WinDLL("Kernel32", use_last_error=True)
    usr = ct.WinDLL("User32", use_last_error=True)
    ptr = ct.c_void_p

    class UserObjectFlags(ct.Structure):
        _fields_ = [("inherit", wt.BOOL), ("reserved", wt.BOOL), ("flags", wt.DWORD)]

    usr.GetProcessWindowStation.argtypes = []
    usr.GetProcessWindowStation.restype = wt.HANDLE
    usr.GetUserObjectInformationW.argtypes = [
        wt.HANDLE, ct.c_int, ptr, wt.DWORD, ct.POINTER(wt.DWORD),
    ]
    usr.GetUserObjectInformationW.restype = wt.BOOL
    krn.GetDriveTypeW.argtypes = [wt.LPCWSTR]
    krn.GetDriveTypeW.restype = wt.UINT
    krn.GetCurrentProcess.argtypes = []
    krn.GetCurrentProcess.restype = wt.HANDLE
    krn.CloseHandle.argtypes = [wt.HANDLE]
    krn.CloseHandle.restype = wt.BOOL
    krn.LocalFree.argtypes = [ptr]
    krn.LocalFree.restype = ptr
    adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE)]
    adv.OpenProcessToken.restype = wt.BOOL
    adv.GetTokenInformation.argtypes = [wt.HANDLE, ct.c_int, ptr, wt.DWORD, ct.POINTER(wt.DWORD)]
    adv.GetTokenInformation.restype = wt.BOOL
    adv.GetNamedSecurityInfoW.argtypes = [wt.LPCWSTR, ct.c_int, wt.DWORD, ct.POINTER(ptr),
                                         ptr, ptr, ptr, ct.POINTER(ptr)]
    adv.GetNamedSecurityInfoW.restype = wt.DWORD
    adv.EqualSid.argtypes = [ptr, ptr]
    adv.EqualSid.restype = wt.BOOL

    flags, size = UserObjectFlags(), wt.DWORD()
    station = usr.GetProcessWindowStation()
    if krn.GetDriveTypeW(path.anchor) != 3:
        return False
    if interactive and (not station or not usr.GetUserObjectInformationW(
            station, 1, ct.byref(flags), ct.sizeof(flags), ct.byref(size)) or not flags.flags & 1):
        return False
    token = wt.HANDLE()
    if not adv.OpenProcessToken(krn.GetCurrentProcess(), 0x0008, ct.byref(token)):
        return False
    owner, descriptor = ptr(), ptr()
    try:
        size = wt.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ct.byref(size))
        if not size.value:
            return False
        data = ct.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, data, size, ct.byref(size)):
            return False
        sid = ct.cast(data, ct.POINTER(ptr))[0]  # TOKEN_USER starts with SID_AND_ATTRIBUTES.Sid.
        if adv.GetNamedSecurityInfoW(str(path), 1, 1, ct.byref(owner), None, None, None, ct.byref(descriptor)):
            return False
        return bool(sid and owner and adv.EqualSid(sid, owner))
    finally:
        if descriptor:
            krn.LocalFree(descriptor)
        krn.CloseHandle(token)


class ExistingOwnerStore(Store):
    """Use an existing schema only; reads are read-only and writes cannot create a DB."""
    def __init__(self, path, *, writable=False):
        self.backend = "sqlite"
        self.path = path
        self._local = local()
        self.mode = "rw" if writable else "ro"

    @contextmanager
    def connect(self):
        existing = getattr(self._local, "db", None)
        if existing is not None:
            yield existing
            return
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=" + self.mode, uri=True, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            yield connection
            if self.mode == "rw":
                connection.commit()


@dataclass(frozen=True)
class HeldProposal:
    project_id: str
    version: str
    title: str
    hold: str
    database: Path
    instance: owner_runtime.Instance | None = None

    @property
    def confirmation(self):
        return f"退回 {self.version[-12:]}"


def _authenticated_path():
    path = configured_database()
    planning.require(windows_interactive_file_owner(path), "需要数据库所有者的 Windows 交互会话。", 403)
    return path


def _held(db, project_id, path, instance=None):
    state = get(db, "planning_cases", project_id)
    project = get(db, "projects", project_id)
    version = state.get("proposal")
    planning.require(state["project_id"] == project["project_id"] == project_id
                     and state["stage"] in ("PROPOSE", "REVIEW_PLAN")
                     and not state["pending"] and not state.get("activation")
                     and isinstance(version, str) and re.fullmatch(r"[a-f0-9]{64}", version),
                     "仅可退回无待处理票的当前暂停提案。")
    stop = planning.denial(db, state)
    planning.require(stop == "NEEDS_OWNER", f"项目不可退回：{stop or 'NOT_HELD'}", 403)
    planning.delivery.checked(db, state)
    return HeldProposal(project_id, version, project["title"], state["direct"]["hold"], path, instance)


@contextmanager
def _policy(instance):
    # The UI is one local process. Never turn on a running service's flags.
    if instance is None:
        yield
        return
    settings = {"CEO_AGENT_PLANNING": instance.planning, "CEO_AGENT_LOCAL_DRAFTS": instance.local_drafts,
                "CEO_AGENT_DOT_ROOT": instance.dot_root}
    before = {key: os.environ.get(key) for key in settings}

    def use(values):
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    use(settings)
    try:
        yield
    finally:
        use(before)


def inspect(project_id):
    pid = str(UUID(project_id.strip()))
    candidates = owner_runtime.active()
    matches = []
    for instance in candidates:
        path = Path(instance.database)
        db = ExistingOwnerStore(path)
        try:
            db.get("projects", pid)
        except KeyError:
            continue
        matches.append((instance, path, db))
    if candidates:
        planning.require(len(matches) == 1, "无法唯一核对项目所属的运行实例，请勿猜测数据库。")
        instance, path, db = matches[0]
        with _policy(instance):
            return _held(db, pid, path, instance)
    if os.environ.get(owner_runtime.OPT_IN) == "1":
        raise ValueError("没有通过验证的本机运行回执，请核对服务是否仍在运行。")
    path = _authenticated_path()
    return _held(ExistingOwnerStore(path), pid, path)


def _recheck_instance(shown):
    if shown.instance is None:
        return _authenticated_path()
    try:
        instance = owner_runtime.load(shown.instance.instance)
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(409, "原运行实例回执已失效，请重新查看。") from None
    planning.require(instance == shown.instance, "运行实例已变更，请重新查看。")
    return Path(instance.database)


def confirm(shown, reason, confirmation):
    path = _recheck_instance(shown)
    planning.require(path == shown.database, "配置的数据库已变更，请重新查看。")
    planning.require(confirmation == shown.confirmation, "确认文字不匹配。", 422)
    reason = (reason or "").strip()
    planning.require(0 < len(reason) <= 2000, "请提供 1–2000 字的实际退回原因。", 422)
    reject_secret(reason)
    db = ExistingOwnerStore(path, writable=True)
    with db.transaction(), _policy(shown.instance):
        locked(db)
        _recheck_instance(shown)
        current = _held(db, shown.project_id, path, shown.instance)
        planning.require(current == shown, "项目或提案已变更，请重新查看。")
        # Existing command preserves the return audit and requires fresh independent review.
        return planning.delivery.send_back(db, shown.project_id, shown.version, reason)


def main():
    # No arguments, stdin payload, remote endpoints, or auto-confirm controls.
    if sys.platform != "win32" or len(sys.argv) != 1:
        return 2
    import tkinter as tk
    from tkinter import messagebox, simpledialog
    root = tk.Tk()
    root.withdraw()
    title = "CEO Agent · 机主退回本地草案"
    try:
        project_id = simpledialog.askstring(title, "请输入要退回的项目完整编号：", parent=root)
        if project_id is None:
            return 2
        shown = inspect(project_id)
        summary = (f"项目：{shown.title}\n项目号：{shown.project_id}\n"
                   f"提案版本：{shown.version}\n暂停原因：{shown.hold}\n数据库：{shown.database}\n"
                   "\n仅退回这个版本，要求重新提案与独立审核；不会批准、派工或发布。")
        reason = simpledialog.askstring(title, summary + "\n\n请输入退回原因（不含凭据）：", parent=root)
        if reason is None:
            return 2
        entered = simpledialog.askstring(title, summary + "\n\n确认请亲自输入：" + shown.confirmation,
                                         parent=root)
        if entered is None:
            return 2
        confirm(shown, reason, entered)
        messagebox.showinfo(title, "已退回该版本，保留审计记录，等待新稿及独立审核。", parent=root)
        return 0
    except HTTPException as exc:
        messagebox.showerror(title, f"未退回（{exc.status_code}）：{exc.detail}", parent=root)
        return 1
    except ValueError as exc:
        detail = str(exc) if str(exc) in (BACKEND_ERROR, "没有通过验证的本机运行回执，请核对服务是否仍在运行。") else "请输入完整项目 UUID。"
        messagebox.showerror(title, "未退回：" + detail, parent=root)
        return 1
    except (OSError, sqlite3.Error):
        messagebox.showerror(title, "未退回。请核对本机已配置数据库和运行权限。", parent=root)
        return 1
    finally:
        root.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
