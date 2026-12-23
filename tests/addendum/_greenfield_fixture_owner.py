"""Windows CI fixture only. Never imported by server, installer or owner workflow."""
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path

from services.control_plane.dsh_cold_scope import identity


def ensure_account_owner(snapshot, set_current):
    """Change only an initially different owner. Return non-sensitive diagnostics."""
    before, dacl = snapshot()
    if not before:
        set_current()
    after, final_dacl = snapshot()
    if not after:
        raise RuntimeError("fixture still has a different Windows file owner")
    if dacl != final_dacl:
        raise RuntimeError("disposable Windows file DACL changed")
    return before, after


def prepare_disposable_db(db, tmp_path):
    """Bind to the one original test file; never set privileges, a group, or a DACL."""
    if db != Path(tmp_path) / "project" / "kernel.sqlite3":
        raise ValueError("only the new test database can be prepared")
    original = identity(db)  # canonical, regular, single-link
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt

    k = c.WinDLL("kernel32", use_last_error=True)
    a = c.WinDLL("advapi32", use_last_error=True)
    ptr, pp = c.c_void_p, c.POINTER(c.c_void_p)
    word = w.DWORD

    def api(lib, name, result, *args):
        f = getattr(lib, name)
        f.argtypes, f.restype = list(args), result
        return f

    get_drive = api(k, "GetDriveTypeW", w.UINT, w.LPCWSTR)
    process = api(k, "GetCurrentProcess", w.HANDLE)
    open_token = api(a, "OpenProcessToken", w.BOOL, w.HANDLE, word, c.POINTER(w.HANDLE))
    token_info = api(a, "GetTokenInformation", w.BOOL, w.HANDLE, c.c_int, ptr, word, c.POINTER(word))
    equal = api(a, "EqualSid", w.BOOL, ptr, ptr)
    get_info = api(a, "GetSecurityInfo", word, w.HANDLE, c.c_int, word, pp, pp, pp, pp, pp)
    sddl = api(a, "ConvertSecurityDescriptorToStringSecurityDescriptorW", w.BOOL, ptr, word, word, pp, c.POINTER(word))
    reopen = api(k, "ReOpenFile", w.HANDLE, w.HANDLE, word, word, word)
    set_info = api(a, "SetSecurityInfo", word, w.HANDLE, c.c_int, word, ptr, ptr, ptr, ptr)
    close = api(k, "CloseHandle", w.BOOL, w.HANDLE)
    free = api(k, "LocalFree", ptr, ptr)

    def checked(ok, stage, error=None):
        if not ok:
            code = c.get_last_error() if error is None else error
            raise RuntimeError(f"disposable Windows file: {stage} (Win32 {code})")

    drive = get_drive(db.anchor)
    if drive != 3:  # DRIVE_FIXED
        raise RuntimeError(f"disposable database is not on a local fixed drive (type {drive})")
    with ExitStack() as stack:
        file = stack.enter_context(db.open("rb"))
        stat = os.fstat(file.fileno())
        if (stat.st_dev, stat.st_ino) != original or stat.st_nlink != 1:
            raise RuntimeError("disposable file handle identity changed")
        handle = msvcrt.get_osfhandle(file.fileno())
        token = w.HANDLE()
        checked(open_token(process(), 0x0008, c.byref(token)), "OpenProcessToken")  # TOKEN_QUERY
        stack.callback(close, token)
        size = word()
        ok = token_info(token, 1, None, 0, c.byref(size))
        error = c.get_last_error()
        checked(not ok and error == 122 and 0 < size.value <= 65536, "TokenUser size", error)
        data = c.create_string_buffer(size.value)
        checked(token_info(token, 1, data, len(data), c.byref(size)), "TokenUser read")
        sid = c.cast(data, pp)[0]  # first member of TOKEN_USER is SID_AND_ATTRIBUTES.Sid
        checked(bool(sid), "empty TokenUser SID", 1337)

        def snapshot():
            with ExitStack() as owned:
                owner, acl, descriptor, display = ptr(), ptr(), ptr(), ptr()
                # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION, one disposable file handle.
                status = get_info(handle, 1, 5, c.byref(owner), None, c.byref(acl), None, c.byref(descriptor))
                checked(status == 0, "GetSecurityInfo(owner,DACL)", status)
                owned.callback(free, descriptor)
                checked(bool(owner) and bool(descriptor), "missing file security information", 1338)
                # Access only: includes protection/inheritance flags, not the owner being changed.
                checked(sddl(descriptor, 1, 4, c.byref(display), None), "DACL serialization")
                owned.callback(free, display)
                return bool(equal(sid, owner)), sha256(c.wstring_at(display.value).encode("utf-16-le")).digest()

        def set_current():
            # Reopen the *same object* for WRITE_OWNER only, not by untrusted file name.
            out = reopen(handle, 0x00080000, 3, 0)
            checked(out not in (None, c.c_void_p(-1).value), "ReOpenFile(WRITE_OWNER)")
            try:
                status = set_info(out, 1, 1, sid, None, None, None)
                checked(status == 0, "SetSecurityInfo(owner only)", status)
            finally:
                close(out)

        before, after = ensure_account_owner(snapshot, set_current)
        if original != identity(db):
            raise RuntimeError("disposable database no longer names original file")
    print(f"disposable owner: local_fixed=True same_user_before={before} same_user_after={after} dacl_unchanged=True")
