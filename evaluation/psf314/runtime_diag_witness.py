"""Real direct CPython Win32/app smoke; no model, live credentials, UI, or grants."""
import sys as _sys
_role='C' if len(_sys.argv)==1 else 'P'
_phase='ENTER'
def _mark(n):
    global _phase
    _phase=n
    _sys.stderr.write('PSFR7 '+_role+' '+n+'\n');_sys.stderr.flush()
def _fault(cls,error,tb):
    kind=('IMPORT' if isinstance(error,ModuleNotFoundError) else 'DLL_IMPORT' if isinstance(error,ImportError)
          else 'OS' if isinstance(error,OSError) else 'CHECK' if isinstance(error,(RuntimeError,ValueError))
          else 'TYPE' if isinstance(error,(KeyError,TypeError,AttributeError)) else 'OTHER')
    name=getattr(error,'name',None)
    modules={'pytest','fastapi','httpx2','psutil','pydantic_core','ssl','sqlite3','venv','packaging','encodings','ctypes',
             '_sqlite3','_ssl','_ctypes','_socket','tests','tests.addendum','tests.addendum._greenfield_fixture_owner'}
    ident=name if type(name) is str and name in modules else 'OTHER'
    code=getattr(error,'winerror',None)
    if type(code) is not int:code=getattr(error,'errno',None)
    num=f'{code:08X}' if type(code) is int and 0<=code<=0xffffffff else 'NA'
    # Only predeclared first-party predicate names; never emit exception text.
    known={'module enumeration':'ENUM','unresolved module':'MODULE_PATH','unqualified native module':'FOREIGN_NATIVE',
           'unmatched loaded interpreter/native modules':'REQUIRED_NATIVE','installed dependency does not match lock':'PINNED_DEP',
           'unsatisfied dependency':'DEP_CLOSURE','wrong Windows AMD64 GIL runtime':'PROFILE','not direct':'DIRECT_PREFIX',
           'foreign loaded module':'FOREIGN_IMPORT','unexpected physical/project DB':'DATABASE','physical account identity':'WRONG_OWNER',
           'not distinct paired listeners':'PORT_PAIR','unexpected interactive discovery':'INTERACTIVE_DISCOVERY',
           'not an authentic direct witness':'PROCESS_WITNESS','foreign port set accepted':'NEGATIVE_PORT','unexpected workload or authority':'WORKLOAD'}
    why=known.get(error.args[0],'OTHER') if len(error.args)==1 and type(error.args[0]) is str else 'OTHER'
    # Return only an allowlisted file tag and bounded source line for this exact public checkout,
    # never an exception message, path, filename, private data or a full traceback.
    base=__file__.replace('\\','/').rsplit('/',3)[0]+'/'
    sites={'evaluation/psf314/runtime_diag_witness.py':'WITNESS','tests/addendum/_greenfield_fixture_owner.py':'FIXTURE',
           'scripts/local_first_run.py':'FIRST_RUN','scripts/dsh_greenfield_source.py':'SOURCE',
           'scripts/dsh_greenfield_launch.py':'LAUNCH','scripts/dsh_greenfield_paths.py':'LAYOUT',
           'services/control_plane/owner_runtime.py':'OWNER_RUNTIME','services/control_plane/owner_return.py':'OWNER_RETURN'}
    site,at='OTHER',0
    while tb is not None:
        f=tb.tb_frame.f_code.co_filename.replace('\\','/')
        if f.startswith(base) and f[len(base):] in sites and 0<tb.tb_lineno<=8191:site,at=sites[f[len(base):]],tb.tb_lineno
        tb=tb.tb_next
    _sys.stderr.write('PSFR7 '+_role+' FAIL '+_phase+' '+kind+' '+ident+' '+num+' '+why+' '+site+' '+str(at)+'\n');_sys.stderr.flush()
_sys.excepthook=_fault
_mark('ENTER')
from contextlib import ExitStack
from pathlib import Path
import ctypes as c,hashlib,json,os,platform,socket,struct,subprocess,sys,sysconfig,uuid
HERE=Path(__file__).resolve(); REPO=HERE.parents[2]
sys.path.insert(0,str(REPO))
def need(ok,msg):
    if not ok:raise RuntimeError(msg)
def modules(root):
    _mark('NATIVE_MODULES')
    from ctypes import wintypes as w
    k=c.WinDLL("kernel32",use_last_error=True)
    k.GetCurrentProcess.argtypes=[];k.GetCurrentProcess.restype=w.HANDLE
    e=k.K32EnumProcessModules;e.argtypes=[w.HANDLE,c.POINTER(w.HMODULE),w.DWORD,c.POINTER(w.DWORD)];e.restype=w.BOOL
    f=k.GetModuleFileNameW;f.argtypes=[w.HMODULE,w.LPWSTR,w.DWORD];f.restype=w.DWORD
    handles=(w.HMODULE*1600)();sz=w.DWORD()
    need(e(k.GetCurrentProcess(),handles,c.sizeof(handles),c.byref(sz)) and 0<sz.value<c.sizeof(handles),"module enumeration")
    result=set();windows=Path(os.environ["SystemRoot"]).resolve(strict=True)
    for h in handles[:sz.value//c.sizeof(w.HMODULE)]:
        b=c.create_unicode_buffer(32768);n=f(h,b,len(b));need(0<n<len(b),"unresolved module")
        p=Path(b.value).resolve(strict=True);need(p.is_relative_to(root) or p.is_relative_to(windows),"unqualified native module")
        if p.is_relative_to(root):result.add(p.relative_to(root).as_posix().casefold())
    required={"python.exe","python314.dll","dlls/_sqlite3.pyd","dlls/sqlite3.dll","dlls/_ssl.pyd"}
    need(required<=result,"unmatched loaded interpreter/native modules")
    return len(result)
def runtime():
    _mark('DEP_IMPORT')
    import encodings,ssl,sqlite3,venv,fastapi,httpx2,pytest,psutil,pydantic_core
    _mark('DEP_METADATA')
    from importlib import metadata
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import Version
    pins={r["name"]:r["version"] for r in json.loads((HERE.parent/"wheels.json").read_text())}
    for key,val in pins.items():
        need(metadata.version(key)==val,"installed dependency does not match lock")
        for dep in metadata.requires(key) or ():
            req=Requirement(dep)
            if req.marker is None or req.marker.evaluate({"extra":""}):
                need(canonicalize_name(req.name) in pins and Version(pins[canonicalize_name(req.name)]) in req.specifier,"unsatisfied dependency")
    _mark('RUNTIME_PROFILE')
    root=Path(sys.executable).resolve(strict=True).parent
    need(os.name=="nt" and sys.implementation.name=="cpython" and sys.version_info[:3]==(3,14,11) and
         platform.machine().lower()=="amd64" and struct.calcsize("P")==8 and sys._is_gil_enabled() and
         not sysconfig.get_config_var("Py_GIL_DISABLED") and sys.flags.isolated and sys.dont_write_bytecode,
         "wrong Windows AMD64 GIL runtime")
    need(Path(sys.prefix).resolve()==Path(sys.base_prefix).resolve()==root and Path(sys._base_executable).samefile(root/"python.exe"),"not direct")
    for m in (encodings,ssl,sqlite3,venv,fastapi,httpx2,pytest,psutil,pydantic_core):
        need(Path(m.__file__).resolve().is_relative_to(root),"foreign loaded module")
    return root,modules(root)
def receiver():
    _mark('RX_IMPORT')
    from services.control_plane import owner_runtime,owner_return
    _mark('RX_REQUEST')
    req=json.loads(sys.stdin.readline()); reg=Path(os.environ["CEO_PSF_FIXTURE_REG"])
    owner_runtime._root=lambda:reg
    # Test account/physical file only. Never claim a real user's interactive presence.
    actual_owner=owner_return.windows_interactive_file_owner
    owner_return.windows_interactive_file_owner=lambda p,**kw:actual_owner(p,interactive=False)
    with ExitStack() as stack:
        from contextlib import closing
        import sqlite3
        _mark('RX_PHYSICAL_DB')
        db=Path(os.environ["CEO_AGENT_DB"]);fd=stack.enter_context(db.open("rb"));physical=os.fstat(fd.fileno())
        q=stack.enter_context(closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)))
        need(q.execute("SELECT id FROM projects").fetchall()==[(req["project"],)] and
             (physical.st_dev,physical.st_ino)==tuple(req["physical"]),"unexpected physical/project DB")
        _mark('RX_LISTENERS')
        pp=[]
        for _ in range(2):
            s=stack.enter_context(socket.socket());s.bind(("127.0.0.1",0));s.listen(2);pp.append(s.getsockname()[1])
        _mark('RX_RECEIPT')
        pub=stack.enter_context(owner_runtime.retained_publication())
        _mark('RX_ACK')
        print(json.dumps(dict(epoch=req["epoch"],runtime_key=pub.item.instance,ports=pp)),flush=True)
        sys.stdin.buffer.read(1)
def exercise(tmp):
    _mark('FIXTURE_IMPORT')
    from tests.addendum._greenfield_fixture_owner import first_owned_instance
    from pytest import MonkeyPatch
    _mark('FIXTURE_CREATE')
    with first_owned_instance(tmp,MonkeyPatch()) as rr:
        return exercise_owned(tmp,rr)
def exercise_owned(tmp,rr):
    root,loaded=runtime()
    _mark('PRODUCT_IMPORT')
    from scripts import dsh_greenfield_source as src,dsh_greenfield_paths as layout,dsh_greenfield_launch as parent
    from services.control_plane.dsh_cold_scope import identity,Ineligible
    from services.control_plane import owner_return,owner_runtime
    from services.control_plane.store import Store
    _mark('DIR_LAYOUT')
    db=Path(rr["database"]);layout.make(db)
    _mark('PHYSICAL_OWNER')
    need(owner_return.windows_interactive_file_owner(db,interactive=False),"physical account identity")
    epoch=str(uuid.uuid4());reg=tmp/"registry";env={**os.environ,"CEO_AGENT_DB":str(db),"CEO_AGENT_DB_BACKEND":"sqlite",
      "CEO_AGENT_PLANNING":"1","CEO_AGENT_LOCAL_DRAFTS":"1","CEO_AGENT_OWNER_RETURN_RECEIPTS":"1","CEO_PSF_FIXTURE_REG":str(reg),
      **layout.values(db)}
    env.pop("RAILWAY_ENVIRONMENT_ID",None);env.pop("__PYVENV_LAUNCHER__",None)
    owner_runtime._root=lambda:reg
    native=owner_return.windows_interactive_file_owner
    exe=root/"python.exe";argv=[str(exe),"-I","-B",str(HERE)]
    _mark('PIN_SOURCE')
    with ExitStack() as held:
        for p in (exe,HERE):
            held.enter_context(src.pinned_read(p,hashlib.sha256(p.read_bytes()).hexdigest()))
        _mark('CHILD_LAUNCH')
        with subprocess.Popen(argv,cwd=db.parent/"runtime-data"/"cwd",env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as sub:
            try:
                _mark('CHILD_HANDSHAKE')
                parent.send(sub.stdin,{"epoch":epoch,"project":rr["project"],"physical":list(identity(db))});a=parent._timed(sub.stdout,30)
                pp=a.pop("ports");need(len(pp)==len(set(pp))==2,"not distinct paired listeners")
                birth=src.Birth(db,identity(db),rr["project"],rr["instance"],"a"*40,epoch,tuple(pp))
                _mark('DISCOVERY')
                if not native(db):
                    try:owner_runtime.load(a["runtime_key"])
                    except ValueError:pass
                    else:raise RuntimeError("unexpected interactive discovery")
                owner_return.windows_interactive_file_owner=lambda p,**kw:native(p,interactive=False)
                _mark('VERIFY_CHILD')
                proof=src.verify_child(sub,birth,a,argv,interpreter=exe,entry=HERE)
                need(proof["authority"]==rr["authority"]=="NONE" and proof["pid"]==proof["launcher_pid"]==sub.pid and
                     proof["launch_layout"]=="DIRECT" and proof["db_file"]==list(identity(db)),"not an authentic direct witness")
                _mark('NEGATIVE_PORT')
                from dataclasses import replace
                try:src.verify_child(sub,replace(birth,ports=(0,0)),a,argv,interpreter=exe,entry=HERE)
                except Ineligible:pass
                else:raise RuntimeError("foreign port set accepted")
            finally:
                owner_return.windows_interactive_file_owner=native;sub.stdin.close()
                try:sub.wait(timeout=8)
                except subprocess.TimeoutExpired:sub.terminate();sub.wait(timeout=4)
    _mark('FINAL_AUTHORITY')
    st=Store(db);need(all(not st.list(k) for k in ("tasks","attempts","grants","policy_grants","host_work_orders","provider_events")) and not st.get("planning_cases",rr["project"])["authorization"],"unexpected workload or authority")
    return {"native_modules":loaded,"paired_listeners":2,"authority":"NONE","direct":True,"human_consent":False}
if __name__=="__main__":
    if "CEO_PSF_FIXTURE_REG" in os.environ:
        receiver();_mark('DONE')
    else:
        from contextlib import redirect_stdout
        with open(os.devnull,"w") as null,redirect_stdout(null):report=exercise(Path(sys.argv[1]))
        _mark('DONE')
        print(json.dumps(report))
