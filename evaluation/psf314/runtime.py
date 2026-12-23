"""Real direct CPython Win32/app smoke; no model, live credentials, UI, or grants."""
from contextlib import ExitStack
from pathlib import Path
import ctypes as c,hashlib,json,os,platform,socket,struct,subprocess,sys,sysconfig,uuid
HERE=Path(__file__).resolve(); REPO=HERE.parents[2]
sys.path.insert(0,str(REPO))
def need(ok,msg):
    if not ok:raise RuntimeError(msg)
def modules(root):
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
    import encodings,ssl,sqlite3,venv,fastapi,httpx2,pytest,psutil,pydantic_core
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
    from services.control_plane import owner_runtime,owner_return
    req=json.loads(sys.stdin.readline()); reg=Path(os.environ["CEO_PSF_FIXTURE_REG"])
    owner_runtime._root=lambda:reg
    # Test account/physical file only. Never claim a real user's interactive presence.
    actual_owner=owner_return.windows_interactive_file_owner
    owner_return.windows_interactive_file_owner=lambda p,**kw:actual_owner(p,interactive=False)
    with ExitStack() as stack:
        from contextlib import closing
        import sqlite3
        db=Path(os.environ["CEO_AGENT_DB"]);fd=stack.enter_context(db.open("rb"));physical=os.fstat(fd.fileno())
        q=stack.enter_context(closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)))
        need(q.execute("SELECT id FROM projects").fetchall()==[(req["project"],)] and
             (physical.st_dev,physical.st_ino)==tuple(req["physical"]),"unexpected physical/project DB")
        pp=[]
        for _ in range(2):
            s=stack.enter_context(socket.socket());s.bind(("127.0.0.1",0));s.listen(2);pp.append(s.getsockname()[1])
        pub=stack.enter_context(owner_runtime.retained_publication())
        print(json.dumps(dict(epoch=req["epoch"],runtime_key=pub.item.instance,ports=pp)),flush=True)
        sys.stdin.buffer.read(1)
def exercise(tmp):
    from tests.addendum._greenfield_fixture_owner import first_owned_instance
    from pytest import MonkeyPatch
    with first_owned_instance(tmp,MonkeyPatch()) as rr:
        return exercise_owned(tmp,rr)
def exercise_owned(tmp,rr):
    root,loaded=runtime()
    from scripts import dsh_greenfield_source as src,dsh_greenfield_paths as layout,dsh_greenfield_launch as parent
    from services.control_plane.dsh_cold_scope import identity,Ineligible
    from services.control_plane import owner_return,owner_runtime
    from services.control_plane.store import Store
    db=Path(rr["database"]);layout.make(db)
    need(owner_return.windows_interactive_file_owner(db,interactive=False),"physical account identity")
    epoch=str(uuid.uuid4());reg=tmp/"registry";env={**os.environ,"CEO_AGENT_DB":str(db),"CEO_AGENT_DB_BACKEND":"sqlite",
      "CEO_AGENT_PLANNING":"1","CEO_AGENT_LOCAL_DRAFTS":"1","CEO_AGENT_OWNER_RETURN_RECEIPTS":"1","CEO_PSF_FIXTURE_REG":str(reg),
      **layout.values(db)}
    env.pop("RAILWAY_ENVIRONMENT_ID",None);env.pop("__PYVENV_LAUNCHER__",None)
    owner_runtime._root=lambda:reg
    native=owner_return.windows_interactive_file_owner
    exe=root/"python.exe";argv=[str(exe),"-I","-B",str(HERE)]
    with ExitStack() as held:
        for p in (exe,HERE):
            held.enter_context(src.pinned_read(p,hashlib.sha256(p.read_bytes()).hexdigest()))
        with subprocess.Popen(argv,cwd=db.parent/"runtime-data"/"cwd",env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as sub:
            try:
                parent.send(sub.stdin,{"epoch":epoch,"project":rr["project"],"physical":list(identity(db))});a=parent._timed(sub.stdout,30)
                pp=a.pop("ports");need(len(pp)==len(set(pp))==2,"not distinct paired listeners")
                birth=src.Birth(db,identity(db),rr["project"],rr["instance"],"a"*40,epoch,tuple(pp))
                if not native(db):
                    try:owner_runtime.load(a["runtime_key"])
                    except ValueError:pass
                    else:raise RuntimeError("unexpected interactive discovery")
                owner_return.windows_interactive_file_owner=lambda p,**kw:native(p,interactive=False)
                proof=src.verify_child(sub,birth,a,argv,interpreter=exe,entry=HERE)
                need(proof["authority"]==rr["authority"]=="NONE" and proof["pid"]==proof["launcher_pid"]==sub.pid and
                     proof["launch_layout"]=="DIRECT" and proof["db_file"]==list(identity(db)),"not an authentic direct witness")
                from dataclasses import replace
                try:src.verify_child(sub,replace(birth,ports=(0,0)),a,argv,interpreter=exe,entry=HERE)
                except Ineligible:pass
                else:raise RuntimeError("foreign port set accepted")
            finally:
                owner_return.windows_interactive_file_owner=native;sub.stdin.close()
                try:sub.wait(timeout=8)
                except subprocess.TimeoutExpired:sub.terminate();sub.wait(timeout=4)
    st=Store(db);need(all(not st.list(k) for k in ("tasks","attempts","grants","policy_grants","host_work_orders","provider_events")) and not st.get("planning_cases",rr["project"])["authorization"],"unexpected workload or authority")
    return {"native_modules":loaded,"paired_listeners":2,"authority":"NONE","direct":True,"human_consent":False}
if __name__=="__main__":
    if "CEO_PSF_FIXTURE_REG" in os.environ:receiver()
    else:
        from contextlib import redirect_stdout
        with open(os.devnull,"w") as null,redirect_stdout(null):report=exercise(Path(sys.argv[1]))
        print(json.dumps(report))
