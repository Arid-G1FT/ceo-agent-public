"""Fixed read-only Windows Installer ABI for four projections; no install, SQL input or fallback."""
import ctypes as C
import os,stat
from contextlib import contextmanager
from pathlib import Path

# Microsoft msiquery.h: MSIHANDLE=UINT, BOOL=int, LPCWSTR/LPWSTR and output pointers are pointer-sized.
U=C.c_uint32;I=C.c_int32;P=C.POINTER(U);W=C.c_wchar_p
PROJECTIONS=(
 ('dirs','Directory',('Directory','Directory_Parent','DefaultDir'),('id','parent','name'),('s','s?','s')),
 ('components','Component',('Component','Directory_'),('id','dir'),('s','s')),
 ('files','File',('File','Component_','FileName','FileSize','Sequence','Attributes'),('id','component','name','size','sequence','attributes'),('s','s','s','i','i','i?')),
 ('media','Media',('DiskId','LastSequence','Cabinet'),('disk','last','cabinet'),('i','i','s?')))
class Block(Exception):
    def __init__(self,stage,table,rc=0):
        super().__init__(stage,table,int(rc))
def checked(rc,stage,table):
    if rc:raise Block(stage,table,rc)
@contextmanager
def handle(api,h,table):
    try:yield h.value
    finally:checked(api.MsiCloseHandle(h.value),'CLOSE',table)
def abi():
    # LOAD_LIBRARY_SEARCH_SYSTEM32. No PATH search or DLL from a fixture.
    a=C.WinDLL('msi.dll',winmode=0x800)
    for k,result,args in (
      ('MsiOpenDatabaseW',U,(W,W,P)),('MsiDatabaseOpenViewW',U,(U,W,P)),('MsiViewExecute',U,(U,U)),
      ('MsiViewFetch',U,(U,P)),('MsiRecordGetFieldCount',U,(U,)),('MsiRecordIsNull',I,(U,U)),
      ('MsiRecordGetInteger',I,(U,U)),('MsiRecordGetStringW',U,(U,U,C.POINTER(C.c_wchar),P)),('MsiViewClose',U,(U,)),('MsiCloseHandle',U,(U,))):
        f=getattr(a,k);f.argtypes=args;f.restype=result
    return a
PACKAGE_ROWS={'dirs':12000,'components':12000,'files':10000,'media':1024}  # existing R3 paths() limits
def read(api,path,*,package=False):
    if type(package) is not bool:raise Block('PROFILE','db')
    db=U()
    # NULL persist argument is MSIDBOPEN_READONLY, not transact/create.
    checked(api.MsiOpenDatabaseW(str(path),None,C.byref(db)),'OPEN','db')
    if not db.value:raise Block('DB_HANDLE','db')
    result={}
    with handle(api,db,'db') as dbh:
        for t,name,cols,keys,kinds in PROJECTIONS:
            sql='SELECT '+','.join('`'+c+'`' for c in cols)+' FROM `'+name+'`'+(' ORDER BY `DiskId`' if t=='media' else '')
            vh=U();checked(api.MsiDatabaseOpenViewW(dbh,sql,C.byref(vh)),'QUERY',t)
            if not vh.value:raise Block('VIEW_HANDLE',t)
            with handle(api,vh,t) as view:
                checked(api.MsiViewExecute(view,0),'EXECUTE',t);rows=[]
                try:
                    while True:
                        rh=U();rc=api.MsiViewFetch(view,C.byref(rh))
                        if rc and rh.value:
                            # Fresh out handle was zero-initialised. Never close the already-owned
                            # database/view via this anomalous path; always reject the contradiction.
                            if rh.value not in {dbh,view}:checked(api.MsiCloseHandle(rh.value),'CLOSE',t)
                            raise Block('FETCH_CONTRADICTION',t,rc)
                        if rc==259 and not rh.value:break  # ERROR_NO_MORE_ITEMS
                        checked(rc,'FETCH',t)
                        if not rh.value:raise Block('RECORD_HANDLE',t)
                        with handle(api,rh,t) as rec:
                            if len(rows)>=(PACKAGE_ROWS[t] if package else 8):raise Block('ROW_LIMIT',t)
                            count=api.MsiRecordGetFieldCount(rec)
                            if count!=len(cols):raise Block('WIDTH',t,min(count,64))
                            row={}
                            for col,(key,kind) in enumerate(zip(keys,kinds),1):
                                if api.MsiRecordIsNull(rec,col):
                                    if not kind.endswith('?'):raise Block('REQUIRED_NULL',t)
                                    value=None
                                elif kind[0]=='i':
                                    value=api.MsiRecordGetInteger(rec,col)
                                    if value==-2147483648:raise Block('INVALID_INT',t)
                                else:
                                    size=U(512);buf=C.create_unicode_buffer(512)
                                    checked(api.MsiRecordGetStringW(rec,col,buf,C.byref(size)),'STRING',t)
                                    if size.value>=512 or len(buf.value)!=size.value:raise Block('STRING_SIZE',t)
                                    value=buf.value
                                row[key]=value
                            rows.append(row)
                finally:checked(api.MsiViewClose(view),'END_QUERY',t)
                result[t]={'count':len(rows),'rows':rows}
    return result

def real_fixture(path,top):
    # Called only by the guarded workflow entry, with its own exclusive directory.
    if os.name!='nt' or path.name!='fixture.msi' or path.parent.name!='reader-control' or not path.parent.parent.name.startswith('psf314-') or path.parent.parent.parent!=top or path.resolve(strict=True)!=path:
        raise Block('FIXTURE','db')
    for p in (path.parent.parent,path.parent,path):
        st=p.lstat()
        if getattr(st,'st_file_attributes',0)&1024:raise Block('FIXTURE','db')
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or not 0<st.st_size<=131072:raise Block('FIXTURE','db')
    before=path.read_bytes()
    out=read(abi(),path)
    if path.read_bytes()!=before:raise Block('FIXTURE_CHANGED','db')
    return out
