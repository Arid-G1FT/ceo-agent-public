"""Windows CI fixture only. Set the initial security of one *new* staged SQLite file."""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import os
from pathlib import Path

from services.control_plane.dsh_cold_scope import identity


def check_new_stage(path, tmp, mode, exist_ok):
    relative = path.relative_to(tmp)
    if (not tmp.is_absolute() or tmp.resolve(strict=True) != tmp or len(relative.parts) != 3
            or not relative.parts[0].startswith(".ceo-initialize-") or relative.parts[1:] != ("instance","kernel.sqlite3")
            or path.parent.resolve(strict=True) != path.parent or mode != 0o600 or exist_ok is not False
            or os.path.lexists(path)):
        raise ValueError("only a new original first-run fixture file may be created")


def validate_dacl(ace, expected, count, control):
    # One byte-exact allow ACE for the token user only, with FILE_ALL_ACCESS.
    # The protected, present DACL cannot inherit additional access from the directory.
    if count != 1 or (control & 0x1004) != 0x1004 or not ace or ace != expected:
        raise RuntimeError(f"wrong initial Windows fixture DACL (ACE count {count}, control {control:#x})")


@contextmanager
def owner_at_creation():
    """Yield private CREATE_NEW and read-only identity/ACL inspection; no owner mutation API."""
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt
    k = c.WinDLL("kernel32", use_last_error=True)
    a = c.WinDLL("advapi32", use_last_error=True)
    ptr, pp = c.c_void_p, c.POINTER(c.c_void_p)
    dword = w.DWORD

    class SecAttr(c.Structure):
        _fields_ = [("nLength",dword),("lpSecurityDescriptor",ptr),("bInheritHandle",w.BOOL)]

    class AclInfo(c.Structure):
        _fields_ = [("AceCount",dword),("AclBytesInUse",dword),("AclBytesFree",dword)]

    class AceHeader(c.Structure):
        _fields_ = [("AceType",c.c_ubyte),("AceFlags",c.c_ubyte),("AceSize",w.WORD)]

    def api(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = list(args), result
        return fn

    drive = api(k,"GetDriveTypeW",w.UINT,w.LPCWSTR)
    process = api(k,"GetCurrentProcess",w.HANDLE)
    open_token = api(a,"OpenProcessToken",w.BOOL,w.HANDLE,dword,c.POINTER(w.HANDLE))
    token_info = api(a,"GetTokenInformation",w.BOOL,w.HANDLE,c.c_int,ptr,dword,c.POINTER(dword))
    sid_text = api(a,"ConvertSidToStringSidW",w.BOOL,ptr,pp)
    from_sddl = api(a,"ConvertStringSecurityDescriptorToSecurityDescriptorW",w.BOOL,w.LPCWSTR,dword,pp,c.POINTER(dword))
    get_dacl = api(a,"GetSecurityDescriptorDacl",w.BOOL,ptr,c.POINTER(w.BOOL),pp,c.POINTER(w.BOOL))
    get_ctrl = api(a,"GetSecurityDescriptorControl",w.BOOL,ptr,c.POINTER(w.WORD),c.POINTER(dword))
    get_acl_info = api(a,"GetAclInformation",w.BOOL,ptr,ptr,dword,c.c_int)
    get_ace = api(a,"GetAce",w.BOOL,ptr,dword,pp)
    equal = api(a,"EqualSid",w.BOOL,ptr,ptr)
    get_info = api(a,"GetSecurityInfo",dword,w.HANDLE,c.c_int,dword,pp,pp,pp,pp,pp)
    create = api(k,"CreateFileW",w.HANDLE,w.LPCWSTR,dword,dword,c.POINTER(SecAttr),dword,dword,w.HANDLE)
    close = api(k,"CloseHandle",w.BOOL,w.HANDLE)
    free = api(k,"LocalFree",ptr,ptr)

    def checked(ok, stage, code=None):
        if not ok:
            raise RuntimeError(f"disposable Windows file: {stage} (Win32 {c.get_last_error() if code is None else code})")

    def acl_state(sd):
        present, defaulted, acl = w.BOOL(),w.BOOL(),ptr()
        checked(get_dacl(sd,c.byref(present),c.byref(acl),c.byref(defaulted)),"read DACL")
        checked(present and acl,"DACL must be present and non-NULL",1336)
        info,ace,control,rev = AclInfo(),ptr(),w.WORD(),dword()
        checked(get_ctrl(sd,c.byref(control),c.byref(rev)),"read security control")
        checked(get_acl_info(acl,c.byref(info),c.sizeof(info),2),"read ACL size")
        if info.AceCount != 1:
            raise RuntimeError(f"fixture DACL must have one ACE (got {info.AceCount})")
        checked(get_ace(acl,0,c.byref(ace)),"read ACE")
        h = c.cast(ace,c.POINTER(AceHeader)).contents
        checked(h.AceType==0 and h.AceFlags==0 and 8<h.AceSize<=info.AclBytesInUse-8,"ordinary file allow ACE required",1336)
        return c.string_at(ace.value,h.AceSize),info.AceCount,control.value

    with ExitStack() as stack:
        token=w.HANDLE()
        checked(open_token(process(),0x0008,c.byref(token)),"OpenProcessToken")  # TOKEN_QUERY only
        stack.callback(close,token)
        size=dword()
        ok=token_info(token,1,None,0,c.byref(size)); code=c.get_last_error()
        checked(not ok and code==122 and 0<size.value<=65536,"TokenUser size",code)
        data=c.create_string_buffer(size.value)
        checked(token_info(token,1,data,len(data),c.byref(size)),"TokenUser")
        sid=c.cast(data,pp)[0]  # first member of TOKEN_USER
        sid_string,requested=ptr(),ptr()
        checked(sid_text(sid,c.byref(sid_string)),"encode OS token SID")
        stack.callback(free,sid_string)
        user=c.wstring_at(sid_string.value)
        # Explicit *initial* owner and private protected DACL. Not a grant on an existing file.
        checked(from_sddl(f"O:{user}D:P(A;;FA;;;{user})",1,c.byref(requested),None),"build creation descriptor")
        stack.callback(free,requested)
        expected,count,ctrl=acl_state(requested);validate_dacl(expected,expected,count,ctrl)
        attrs=SecAttr(c.sizeof(SecAttr),requested,False)

        def state(file,path):
            st=os.fstat(file.fileno()); physical=(st.st_dev,st.st_ino)
            if physical!=identity(path) or st.st_nlink!=1:raise RuntimeError("fixture file identity changed")
            owner,acl,sd=ptr(),ptr(),ptr()
            status=get_info(msvcrt.get_osfhandle(file.fileno()),1,5,c.byref(owner),None,c.byref(acl),None,c.byref(sd))
            checked(status==0,"query original owner and DACL",status)
            try:
                if not owner or not equal(sid,owner):raise RuntimeError("created file is not owned by the current account")
                actual,n,flags=acl_state(sd);validate_dacl(actual,expected,n,flags)
                return physical,flags,sha256(actual).digest()
            finally:
                free(sd)

        def new_file(path):
            if drive(path.anchor)!=3:raise RuntimeError("fixed local volume required")
            handle=create(str(path),0xC0000000,3,c.byref(attrs),1,0x80,None)  # generic read/write, CREATE_NEW
            checked(handle not in (None,c.c_void_p(-1).value),"CREATE_NEW secured file")
            try:fd=msvcrt.open_osfhandle(handle,os.O_RDWR|os.O_BINARY)
            except BaseException:
                close(handle);raise
            with os.fdopen(fd,"r+b") as file:return state(file,path)

        def observe(path):
            with path.open("rb") as file:return state(file,path)

        yield new_file,observe


@contextmanager
def first_owned_instance(tmp,monkeypatch):
    """Only replace first_instance's exclusive empty-file creation. Actual registration/SQLite/publish unchanged."""
    from scripts.local_first_run import first_instance
    seen=[]
    with owner_at_creation() as (create,observe):
        def create_stage(path,mode=0o666,exist_ok=True):
            check_new_stage(path,tmp,mode,exist_ok)
            if seen:raise RuntimeError("unexpected second staging file")
            seen.append(create(path))
        with monkeypatch.context() as m:
            m.setattr(Path,"touch",create_stage)
            result=first_instance(tmp/"project","synthetic")
        path=tmp/"project"/"kernel.sqlite3"
        def verify():
            if (len(seen)!=1 or Path(result["database"])!=path or observe(path)!=seen[0]):
                raise RuntimeError("file, owner or DACL disagrees with original fixture creation")
        verify()
        try:yield result
        finally:verify()
