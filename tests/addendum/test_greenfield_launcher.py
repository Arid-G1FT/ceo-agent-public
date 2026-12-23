"""Real private child, real SQLite and loopback listeners; native security adapter/model/owner are simulated."""
from contextlib import closing
from datetime import timedelta
from pathlib import Path
import json,os,subprocess,sys,socket,time
from types import SimpleNamespace
from urllib.request import urlopen,Request
from urllib.error import HTTPError
from uuid import uuid4
import psutil,pytest
from scripts import local_kernel,dsh_greenfield_launch as parent,dsh_greenfield_service as child,dsh_greenfield_source as source
from scripts.local_first_run import first_instance
from scripts import dsh_greenfield_paths as layout
from packages.contracts.schemas import now
from services.control_plane.dsh_cold_scope import Ineligible,identity
from services.control_plane.host_common import fingerprint
from services.control_plane.store import Store
from tests.addendum.test_local_first_run import first_run_workspace  # noqa: F401; shared outside-release tmp_path fixture

def model():
    return dict(id="gpt-6.2-astra",name="fixture",input=["text"],reasoningEfforts={"max":"max"})

def recipe():
    return dict(mode="OFFLINE",materials=[dict(id="example",version="1",summary="fixture")],
       quality="Independent artifact",execution_tools=["text","files"],execution_budget=dict(requests=4,tokens=1000),
       budget=dict(requests=8,tokens=8000,cash_micros=0,max_call_tokens=200),
       expires_at=(now()+timedelta(hours=2)).isoformat(),search_until=(now()+timedelta(hours=1)).isoformat(),
       target=1,max_paths=1,duplicate_limit=1,roundtable=False)

def cfg(root):
    return dict(python_sha="a"*64,program=str(root/"fake-program"),program_sha="b"*64,archive_sha="c"*64,
                consent_sha="d"*64,credential_home=str(root/"fake-resolver"),selected_model=model(),key_env="API_KEY",
                effort="max",sdk_output_tokens=512)

def ports():
    with closing(socket.socket()) as a,closing(socket.socket()) as b:
        for s in (a,b):s.bind(("127.0.0.1",0))
        return [s.getsockname()[1] for s in (a,b)]

@pytest.mark.parametrize("fault",["scope","route","effort","actor","credential","program pin","args"])
def test_recipe_cannot_inject_unenrolled_source_or_identity(tmp_path,fault):
    c=cfg(tmp_path);b=recipe();scope="one fixture"
    if fault=="scope":scope=""
    if fault=="route":c["selected_model"]["id"]="another-model"
    if fault=="effort":c["effort"]="other"
    if fault=="actor":b["lead"]="b"*64
    if fault=="credential":c["api_key_value"]="not-a-key"
    if fault=="program pin":c["program_sha"]="unversioned"
    if fault=="args":c["args"]=["--extra"]
    with pytest.raises(Ineligible):child.recipe(c,b,scope)

@pytest.mark.parametrize("fault",["other-project","revised","ledger"])
def test_old_instances_do_not_qualify_for_first_registration(tmp_path,fault):
    rr=first_instance(tmp_path/"fresh","fresh")
    db=Store(Path(rr["database"]));pid=rr["project"]; ins=rr["instance"]
    child.check_new(db,pid,ins)
    from services.control_plane.planning import engineering
    if fault=="other-project":engineering.register(db,key="other",goal="irrelevant")
    if fault=="revised":engineering.revise(db,pid,1,"not an empty draft")
    if fault=="ledger":db.insert("settings",{"setting_id":"fixture:old-bill","phase":"STARTED"})
    with pytest.raises(Ineligible):child.check_new(db,pid,ins)
    assert db.get("planning_cases",pid)["stage"]=="SCOPING" and not db.list("tasks")

def test_real_private_child_pair_requires_parent_witness_before_workbench_writes(tmp_path,monkeypatch):
    rr=first_instance(tmp_path/"new","fresh fixture");path=Path(rr["database"]);pid=rr["project"];inst=rr["instance"]
    build="a"*40;epoch=str(uuid4()); pp=ports();opts=cfg(tmp_path);scope="Only fixture material"
    spec=child.recipe(opts,recipe(),scope)
    web=tmp_path/"web";web.mkdir();(web/"index.html").write_text("<html><head></head></html>")
    (web/"assets").mkdir()
    entry=Path(__file__).resolve().with_name("_greenfield_unpaid_child.py")
    argv=[str(Path(sys.executable).resolve()),"-I","-B",str(entry)]
    env={**os.environ,"CEO_AGENT_DB":str(path),"CEO_AGENT_DB_BACKEND":"sqlite","CEO_AGENT_PLANNING":"1",
         "CEO_AGENT_LOCAL_DRAFTS":"1","CEO_AGENT_OWNER_RETURN_RECEIPTS":"1",
         "CEO_GREENFIELD_TEST_REGISTRY":str(tmp_path/"owner-fixture"),"CEO_GREENFIELD_TEST_DIST":str(web)}
    dirs=layout.make(path);env.update(layout.values(path))
    birth=source.Birth(path,identity(path),pid,inst,build,epoch,tuple(pp))
    with (tmp_path/"errors.log").open("w") as err, subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,env=env,cwd=path.parent/"runtime-data"/"cwd") as sub:
        try:
            parent.send(sub.stdin,dict(epoch=epoch,instance=inst,build=build,project=pid,physical=list(identity(path)),
                                       directories=dirs,ports=pp,installation=opts,brief=spec,scope=scope))
            ack=parent._timed(sub.stdout,15);stamp=int(psutil.Process(sub.pid).create_time()*1000000)
            db=Store(path);assert not db.list("tasks")
            receipt=SimpleNamespace(pid=sub.pid,started=stamp,database=str(path),db_device=birth.physical[0],db_file=birth.physical[1])
            real_load=source.owner_runtime.load
            monkeypatch.setattr(source.owner_runtime,"load",lambda k:receipt)
            from services.control_plane import dsh_cold_desktop
            monkeypatch.setattr(dsh_cold_desktop,"StableProcess",lambda pid,st:SimpleNamespace(alive=lambda:sub.poll() is None,close=lambda:None))
            verify=lambda:source.verify_child(sub,birth,ack,argv,interpreter=Path(argv[0]),entry=entry)
            proof=verify();assert proof["authority"]=="NONE"
            for key,wrong in (("pid",os.getpid()),("db_file",0)):
                prev=getattr(receipt,key);setattr(receipt,key,wrong)
                with pytest.raises(Ineligible):verify()
                setattr(receipt,key,prev)
            from dataclasses import replace
            with pytest.raises(Ineligible):source.verify_child(sub,replace(birth,ports=(1,2)),ack,argv,interpreter=Path(argv[0]),entry=entry)
            sealed={**proof,"directories":dirs,"kind":"FIRST_PARTY_START_NOT_OWNER_CONSENT","runtime_key":ack["runtime_key"],
                    "brief_ref":fingerprint([scope,spec]),"profile_ref":fingerprint(opts)}
            (path.parent/"launch-observation.dpapi").write_text(json.dumps(sealed))
            parent.send(sub.stdin,{"start":epoch})
            assert parent._timed(sub.stdout,25)=={"ready":epoch}
            actual=list((tmp_path/"owner-fixture").glob("*/instance.dpapi"))
            assert [f.parent.name for f in actual]==[ack["runtime_key"]], "one original receipt throughout normal app lifespan"
            # Normal owner discovery must identify this single physical instance. In
            # SCOPING the ordinary business-stage check (not an ambiguous PID) rejects return.
            from services.control_plane import owner_runtime,owner_return
            from fastapi import HTTPException
            with monkeypatch.context() as m:
                m.setattr(owner_runtime,"load",real_load)
                m.setattr(owner_runtime,"_windows",lambda:True)
                m.setattr(owner_runtime,"_root",lambda:tmp_path/"owner-fixture")
                m.setattr(owner_runtime,"_crypt",lambda b,**kw:b)
                m.setattr(owner_runtime,"_process_started",lambda p:int(psutil.Process(p).create_time()*1000000))
                m.setattr(owner_return,"windows_interactive_file_owner",lambda *a,**k:True)
                assert [r.instance for r in owner_runtime.active()]==[ack["runtime_key"]]
                with pytest.raises(HTTPException) as held:owner_return.inspect(pid)
                assert held.value.detail=="仅可退回无待处理票的当前暂停提案。"

            url=f"http://127.0.0.1:{pp[0]}/api/v1/workbench/projects/{pid}"
            with pytest.raises(HTTPError) as failure:urlopen(Request(url+"/native",data=b"{}",headers={"Content-Type":"application/json"}))
            assert failure.value.code==503
            for port in pp:local_kernel.probe(port,inst,build,pid)
            parent.send(sub.stdin,{"opened":epoch})
            with urlopen(url) as response:body=json.load(response)
            assert "INITIAL_BOOTSTRAP_READY" in json.dumps(body)
            assert not db.list("tasks") and not db.list("attempts") and not db.get("planning_cases",pid)["authorization"]
            sub.stdin.close()
            assert sub.wait(timeout=12)==0
            assert not db.list("tasks") and db.get("planning_cases",pid)["stage"]=="SCOPING"
        except BaseException:
            err.flush(); print((tmp_path/"errors.log").read_text()[-2000:]);raise
        finally:
            sub.terminate();sub.wait(timeout=10)

@pytest.mark.skipif(os.name!="nt",reason="actual Windows file sharing semantics")
def test_windows_exe_and_script_are_pinned_without_write_or_delete(tmp_path):
    import hashlib
    p=tmp_path/"fixture.py";p.write_bytes(b"original")
    with source.pinned_read(p,hashlib.sha256(b"original").hexdigest()) as verify:
        with pytest.raises(OSError):p.write_bytes(b"changed")
        with pytest.raises(OSError):p.rename(tmp_path/"elsewhere")
        verify()
    p.write_bytes(b"changed")


def test_enrollment_requires_authentic_consent_then_is_release_and_profile_bound(tmp_path,monkeypatch):
    from scripts import dsh_greenfield_profile as enrolled
    from services.control_plane import owner_runtime,windows_consent
    data=cfg(tmp_path); signed=[]
    check=lambda cfg,presenter: None if cfg["consent_sha"]==presenter else pytest.fail("wrong enrolled presenter")
    monkeypatch.setattr(enrolled,"verify_files",check)
    monkeypatch.setattr(enrolled,"_path",lambda key:tmp_path/key/"profile.dpapi")
    monkeypatch.setattr(local_kernel,"verify_release",lambda *args:None)
    monkeypatch.setattr(owner_runtime,"_private_dir",lambda p:p.mkdir())
    monkeypatch.setattr(owner_runtime,"_crypt",lambda raw,**k:raw)
    monkeypatch.setattr(windows_consent,"request",lambda *x:signed.append(x))
    import hashlib
    from scripts import dsh_release_material as material
    monkeypatch.setattr(material,"inventory",lambda *a:{"synthetic":True})
    def persist():
        return enrolled._enroll_verified(data,build="b"*40,presenter_sha=data["consent_sha"],
            material_sha=hashlib.sha256(material.encoded({"synthetic":True})).hexdigest(),check_material=lambda:None)
    key=persist()
    assert len(signed)==1 and "不付费" in signed[0][1] and enrolled.load(key,"b"*40)==data
    with pytest.raises(Ineligible):enrolled.load(key,"c"*40)
    f=enrolled._path(key); t=json.loads(f.read_bytes());t["installation"]["sdk_output_tokens"]+=1;f.write_text(json.dumps(t))
    with pytest.raises(Ineligible):enrolled.load(key,"b"*40)
    monkeypatch.setattr(windows_consent,"request",lambda *x:(_ for _ in ()).throw(RuntimeError("cancelled")))
    before=list(tmp_path.iterdir())
    with pytest.raises(RuntimeError,match="cancelled"):persist()
    assert list(tmp_path.iterdir())==before


def test_existing_destination_refused_even_before_reading_any_profile_or_configuration(tmp_path,monkeypatch):
    # A native launch is not attempted even if an old directory contains a project.
    rr=first_instance(tmp_path/"old","existing")
    db=Store(Path(rr["database"])); before=db.list("planning_cases")
    with pytest.raises(Ineligible):
        parent.launch_new(tmp_path/"old",goal="should not import",scope="...",brief={},enrollment="invalid",
                          build="a"*40,ports=[12120,18120],on_ready=lambda *_: pytest.fail("no handoff"))
    assert db.list("planning_cases")==before and not db.list("attempts")


def test_paths_use_real_governance_and_ledger_resolvers_for_new_db_only(tmp_path,monkeypatch):
    from services.control_plane.governance import workspace_destination
    from adapters.executors.kimi_code.provider import ledger_path
    r=first_instance(tmp_path/'fresh','only fixture');db=Path(r["database"]);root=db.parent/"runtime-data"
    ids=layout.make(db)
    for k,v in layout.values(db).items():monkeypatch.setenv(k,v)
    monkeypatch.chdir(root/"cwd");layout.check_env(db,ids)
    assert ledger_path()==root/"ledger"/"provider.json"
    order={"project_id":r["project"],"charter":{"rules":{"tools":["files"],"write":["note.md"]}}}
    assert workspace_destination(order,"write","note.md")==root/"workspaces"/r["project"]/"note.md"
    assert Path(os.environ['CEO_AGENT_ARTIFACTS']).parent==root
    with pytest.raises(FileExistsError):layout.make(db)
    monkeypatch.setenv("CEO_AGENT_BACKUPS",str(tmp_path))
    with pytest.raises(Ineligible):layout.check_env(db,ids)


def test_replaced_or_redirected_root_is_not_an_original_workspace(tmp_path):
    db=tmp_path/"fresh.sqlite";db.touch()
    original=layout.make(db)
    root=tmp_path/"runtime-data";workspace=root/"workspaces"
    workspace.rename(root/"old")
    workspace.mkdir()
    assert layout.capture(db)!=original
    workspace.rmdir()
    try:workspace.symlink_to(tmp_path,target_is_directory=True)
    except OSError:pytest.skip("directory symlink privilege unavailable")
    with pytest.raises(Ineligible):layout.capture(db)


@pytest.mark.skipif(os.name!="nt" or sys.implementation.name!="cpython" or sys.version_info[:2]!=(3,12),
                    reason="real supported Windows CPython 3.12 venv redirector required")
def test_real_windows_readme_venv_uses_original_base_child_and_dedicated_store(tmp_path,monkeypatch):
    """No desktop, owner approval, enrolled customer profile, or provider. All OS source checks are real."""
    import hashlib,venv
    from contextlib import ExitStack
    from services.control_plane import owner_return,owner_runtime
    envdir=tmp_path/"venv"
    venv.EnvBuilder(with_pip=False,system_site_packages=True).create(envdir)
    # If pytest itself lives in a venv, its installed dependencies are not available via
    # system_site_packages of a nested venv. Add just the original test dependency roots.
    import site
    sites=[Path(d) for d in site.getsitepackages() if Path(d).is_dir() and Path(d).name.lower()=="site-packages"]
    (envdir/"Lib"/"site-packages"/"test-dependencies.pth").write_text("\n".join(map(str,sites))+"\n",encoding="utf8")
    interpreter=envdir/"Scripts"/"python.exe";cfg=envdir/"pyvenv.cfg";base=Path(sys._base_executable).resolve(strict=True)
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    spec=source.Venv(base,cfg,digest(base),digest(cfg))
    from tests.addendum._greenfield_fixture_owner import first_owned_instance
    with first_owned_instance(tmp_path,monkeypatch) as rr:
        db=Path(rr["database"]);layout.make(db)
        assert rr["authority"]=="NONE" and not Store(db).list("tasks")
        assert owner_return.windows_interactive_file_owner(db,interactive=False), "native physical file-owner check failed"
        entry=Path(__file__).resolve().with_name("_greenfield_windows_venv.py")
        argv=[str(interpreter),"-I","-B",str(entry)]
        epoch=str(uuid4());reg=tmp_path/"registry"
        env={**os.environ,"CEO_AGENT_DB":str(db),"CEO_AGENT_DB_BACKEND":"sqlite","CEO_AGENT_PLANNING":"1",
             "CEO_AGENT_LOCAL_DRAFTS":"1","CEO_AGENT_OWNER_RETURN_RECEIPTS":"1","CEO_GREENFIELD_TEST_REGISTRY":str(reg)}
        env.pop("RAILWAY_ENVIRONMENT_ID",None);env.pop("__PYVENV_LAUNCHER__",None)
        env.update(layout.values(db))
        monkeypatch.setattr(owner_runtime,"_root",lambda:reg)
        native_owner=owner_return.windows_interactive_file_owner
        monkeypatch.setattr(owner_return,"windows_interactive_file_owner",lambda path,**_:native_owner(path,interactive=False))
        with ExitStack() as held:
            for p,s in [(interpreter,digest(interpreter)),(entry,digest(entry)),(base,spec.base_sha),(cfg,spec.config_sha)]:
                held.enter_context(source.pinned_read(p,s))
            with subprocess.Popen(argv,env=env,cwd=db.parent/"runtime-data"/"cwd",stdin=subprocess.PIPE,stdout=subprocess.PIPE) as sub:
                try:
                    parent.send(sub.stdin,{"epoch":epoch,"installation":{"python_venv":{"base":str(base),"base_sha":spec.base_sha,"config_sha":spec.config_sha}}})
                    answer=parent._timed(sub.stdout,25)
                    # Account ownership proves no interactive sign-in. Keep authentic
                    # default discovery fail-closed when this runner has no desktop.
                    if not native_owner(db):
                        with monkeypatch.context() as m:
                            m.setattr(owner_return,"windows_interactive_file_owner",native_owner)
                            with pytest.raises(ValueError,match="owner receipt database identity changed"):
                                owner_runtime.load(answer["runtime_key"])
                    pp=answer.pop("ports");assert len(set(pp))==2
                    birth=source.Birth(db,identity(db),rr["project"],rr["instance"],"a"*40,epoch,tuple(pp))
                    witness=source.verify_child(sub,birth,answer,argv,interpreter=interpreter,entry=entry,venv=spec)
                    assert witness["authority"]=="NONE" and witness["pid"]!=witness["launcher_pid"]==sub.pid
                    assert witness["launch_layout"]=="CPYTHON312_WINDOWS_VENV"
                    with pytest.raises(Ineligible):source.verify_child(sub,birth,answer,argv,interpreter=interpreter,entry=entry)
                    assert not Store(db).list("tasks")
                finally:
                    sub.stdin.close();sub.wait(timeout=15)


def test_venv_layout_only_accepts_receipted_immediate_base_with_original_arguments(tmp_path,monkeypatch):
    """Offline conformance only. Hosted Windows test exercises actual OS process and receipt separately."""
    from dataclasses import replace
    from services.control_plane import dsh_cold_desktop
    rr=first_instance(tmp_path/"project","fixture");db=Path(rr["database"]);layout.make(db)
    exe,base,entry,cfgfile=(tmp_path/n for n in ("wrapper","base","entry","cfg"))
    for f in (exe,base,entry,cfgfile):f.write_text("fixture")
    argv=[str(exe),"-I","-B",str(entry)];pp=ports()
    birth=source.Birth(db,identity(db),rr["project"],rr["instance"],"a"*40,str(uuid4()),tuple(pp))
    sid="1"*32;sub=SimpleNamespace(pid=11001,args=argv,poll=lambda:None)
    receipt=SimpleNamespace(pid=11002,started=3,database=str(db),db_device=birth.physical[0],db_file=birth.physical[1])
    path=db.parent/"runtime-data"/"cwd"
    fake=lambda owner:SimpleNamespace(ppid=lambda:sub.pid if owner else os.getpid(),create_time=lambda:2 if owner else 1,
             cmdline=lambda:[str(base),*argv[1:]] if owner else argv,exe=lambda:str(base if owner else exe),
             cwd=lambda:str(path),net_connections=lambda **_: [SimpleNamespace(status="LISTEN",laddr=SimpleNamespace(ip="127.0.0.1",port=p)) for p in pp] if owner else [])
    direct=fake(False);host=fake(True)
    monkeypatch.setattr(source.owner_runtime,"load",lambda key: receipt if key==sid else pytest.fail("wrong registry key"))
    monkeypatch.setattr(psutil,"Process",lambda pid:{11001:direct,11002:host}[pid])
    monkeypatch.setattr(dsh_cold_desktop,"StableProcess",lambda *args:SimpleNamespace(alive=lambda:args==(11002,3),close=lambda:None))
    spec=source.Venv(base,cfgfile,"0"*64,"1"*64)
    verify=lambda:source.verify_child(sub,birth,{"epoch":birth.epoch,"runtime_key":sid},argv,interpreter=exe,entry=entry,venv=spec)
    assert verify()["pid"]==11002 and verify()["authority"]=="NONE"
    for attr,bad in (("ppid",lambda:9002),("exe",lambda:str(exe)),("cmdline",lambda:[str(base),str(entry)]),("cwd",lambda:str(tmp_path))):
        with monkeypatch.context() as m:
            m.setattr(host,attr,bad)
            with pytest.raises(Ineligible):verify()
    with monkeypatch.context() as m:
        m.setattr(direct,"net_connections",host.net_connections)
        with pytest.raises(Ineligible):verify()


@pytest.mark.parametrize(("ace","n","control","allowed"),[
    (b"owner",1,0x1004,True),(b"other",1,0x1004,False),(b"owner",2,0x1004,False),
    (b"owner",1,0x0004,False),(b"owner",1,0x1000,False),(b"",1,0x1004,False),
])
def test_fixture_requires_an_exact_single_private_owner_ace(ace,n,control,allowed):
    from tests.addendum._greenfield_fixture_owner import validate_dacl
    if allowed:validate_dacl(ace,b"owner",n,control)
    else:
        with pytest.raises(RuntimeError,match="wrong initial Windows fixture DACL"):
            validate_dacl(ace,b"owner",n,control)


@pytest.mark.parametrize("case",["new","existing","unrelated","wrong-mode","would-reuse"])
def test_only_new_original_stage_may_supply_creation_attributes(tmp_path,case):
    from tests.addendum._greenfield_fixture_owner import check_new_stage
    folder=tmp_path/".ceo-initialize-test"/"instance";folder.mkdir(parents=True)
    target=folder/("unrelated.db" if case=="unrelated" else "kernel.sqlite3")
    if case=="existing":target.write_bytes(b"unchanged")
    if case=="new":
        check_new_stage(target,tmp_path,0o600,False)
    else:
        with pytest.raises(ValueError,match="only a new original"):
            check_new_stage(target,tmp_path,0o644 if case=="wrong-mode" else 0o600,case=="would-reuse")
    if case=="existing":assert target.read_bytes()==b"unchanged"

@pytest.mark.parametrize("late_change",[False,True])
def test_fixture_binds_initial_file_to_actual_registration_and_final_readback(tmp_path,monkeypatch,late_change):
    from contextlib import contextmanager, nullcontext
    from tests.addendum import _greenfield_fixture_owner as fixture
    # Portable plumbing proof only: use actual Store and atomic no-replace first_instance.
    events=[];changed=False
    @contextmanager
    def pretend_nt_security():
        def create(path):
            with path.open("xb"):pass
            events.append("created");return identity(path),0x1004,b"initial"
        def observe(path):
            events.append("observed");return identity(path),0x1004,(b"changed" if changed else b"initial")
        yield create,observe
    monkeypatch.setattr(fixture,"owner_at_creation",pretend_nt_security)
    with (pytest.raises(RuntimeError,match="disagrees with original") if late_change else nullcontext()):
        with fixture.first_owned_instance(tmp_path,monkeypatch) as result:
            db=Store(Path(result["database"]))
            assert result["authority"]=="NONE" and not db.list("tasks") and not db.list("grants")
            assert db.get("planning_cases",result["project"])["stage"]=="SCOPING"
            changed=late_change
    assert events==["created","observed","observed"]
