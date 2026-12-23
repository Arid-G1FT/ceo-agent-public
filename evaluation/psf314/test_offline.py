"""Portable behavior/source checks. None is a Windows trust or runtime receipt."""
import copy,hashlib,io,json,os,zipfile
from pathlib import Path
import pytest
from . import material as m,hosted as h,report as r
H="a"*40;S="b"*40
def env():
    ref="refs/heads/"+h.PREFIX+H
    return dict(GITHUB_SHA=H,GITHUB_RUN_ID="123",CEO_PSF_SOURCE=S,RUNNER_OS="Windows",RUNNER_ENVIRONMENT="github-hosted",
        RUNNER_ARCH="X64",GITHUB_ACTIONS="true",GITHUB_REPOSITORY=h.REPO,GITHUB_REPOSITORY_ID=h.REPOID,
        GITHUB_REPOSITORY_OWNER_ID=h.OWNERID,GITHUB_ACTOR_ID=h.OWNERID,GITHUB_ACTOR=h.OWNER,GITHUB_TRIGGERING_ACTOR=h.OWNER,
        GITHUB_REF_TYPE="branch",GITHUB_REF=ref,GITHUB_EVENT_NAME="push",GITHUB_RUN_ATTEMPT="1",GITHUB_WORKFLOW_SHA=H,
        GITHUB_WORKFLOW_REF=h.REPO+"/"+h.FLOW+"@"+ref)
def evt():
    return dict(repository={"id":int(h.REPOID),"full_name":h.REPO,"owner":{"id":int(h.OWNERID)},"fork":False,"private":False},
        sender={"id":int(h.OWNERID),"login":h.OWNER,"type":"User"},created=True,forced=False,deleted=False,
        before="0"*40,after=H,ref=env()["GITHUB_REF"])
def test_context(): assert h.context(env(),evt(),S)==("123",H,S)
@pytest.mark.parametrize("key",list(env()))
def test_wrong_host_context(key):
    with pytest.raises(ValueError):h.context({**env(),key:"other"},evt(),S)
@pytest.mark.parametrize("key,v",[("created",False),("forced",True),("deleted",True),("before","1"*40),("after","a"),("ref","main")])
def test_wrong_event(key,v):
    with pytest.raises(ValueError):h.context(env(),{**evt(),key:v},S)
def test_mismatched_checkout_fork_actor():
    e=evt();e["repository"]["fork"]=True
    for event,sha in [(e,S),(evt(),"c"*40),({**evt(),"sender":{"id":0,"login":h.OWNER,"type":"User"}},S)]:
        with pytest.raises(ValueError):h.context(env(),event,sha)
def sample():
    rows=dict(dirs=[dict(id="TARGETDIR",parent=None,name="SourceDir"),dict(id="InstallDirectory",parent="TARGETDIR",name="."),dict(id="stdlib",parent="InstallDirectory",name="LIB~1|Lib:src")],
              components=[dict(id="c",dir="stdlib")],files=[dict(id="_a.py",component="c",name="ABC~1.PY|alpha.py",size=3,sequence=1,attributes=None)],
              media=[dict(disk=1,last=1,cabinet="#cab1")])
    return {k:{"count":len(v),"rows":v} for k,v in rows.items()}
def records(x,k):return x[k]["rows"]
def add(x,k,r):
    records(x,k).append(r);x[k]["count"]+=1
def test_file_map():
    assert m.paths(sample())=={"_a.py":("Lib/alpha.py",3)}
@pytest.mark.parametrize("path",["../x","a/b",r"a\b","C:target","a.","CON","nul.txt","foo ","A\x00","x|y"])
def test_safe_paths(path):
    with pytest.raises(ValueError):m.component(path)
@pytest.mark.parametrize("what",["external","cycle","foreign","duplicate","size","ambiguous","no-root","empty"])
def test_incomplete_embedded_tables(what):
    x=sample()
    if what=="external":records(x,"media")[0]["cabinet"]="network.cab"
    if what=="cycle":records(x,"dirs")[-1]["parent"]="stdlib"
    if what=="foreign":records(x,"components")[0]["dir"]="TARGETDIR"
    if what=="duplicate":add(x,"files",dict(id="b",component="c",name="ALPHA.PY",size=3,sequence=2,attributes=None));records(x,"media")[0]["last"]=2
    if what=="size":records(x,"files")[0]["size"]=-1
    if what=="ambiguous":add(x,"dirs",records(x,"dirs")[-1])
    if what=="no-root":records(x,"dirs")[1]["parent"]="other"
    if what=="empty":x["files"]={"count":0,"rows":[]}
    with pytest.raises(ValueError):m.paths(x)
def report():
    hashes={k:"1"*64 for k in ("runtime_sha256","wheels_lock_sha256","wheel_layer_sha256","signer","tsa","root","tsa_root","sigstore_sha256")}
    hashes["root"]="5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"
    return dict(format=1,status="REVIEW_REQUIRED",version="3.14.11",scope="HOSTED_EXTRACTED_DIRECT_ONLY",run="123",head=H,source=S,
        exe_sha256=m.EXE_SHA,identity="hugo@python.org",issuer="https://github.com/login/oauth",authority="NONE",consent=False,paid=False,
        extract_passes=2,paired_listeners=2,test_passed=2,keys={k:"2"*64 for k in m.KEYS},utc="2026-12-07T04:20:40Z",
        files=1200,wheels=25,native_modules=27,**hashes)
def test_exclusive_receipt(tmp_path):
    p=tmp_path/"out";b=m.packed(report());r.atomic(p,b);sha=hashlib.sha256(b).hexdigest()
    assert r.read(p,"123",H,S,sha)==report()
    with pytest.raises(FileExistsError):r.atomic(p,b"unchosen")
    assert p.read_bytes()==b
@pytest.mark.parametrize("field,val",[("consent",True),("paid",0),("keys",{}),("status","PASS"),("files",True),("wheels",24),
    ("root","truncated"),("root","c"*64),("note","raw log"),("test_passed",1),("head","x"),("version","3.12.10"),("scope","INSTALLED")])
def test_truthful_narrow_schema(field,val):
    with pytest.raises(ValueError):r.sealed({**report(),field:val},"123",H,S)
def test_no_raw_stale_or_missing(tmp_path):
    p=tmp_path/"receipt";p.write_bytes(b"{}")
    with pytest.raises(ValueError):r.read(p,"123",H,S,"0"*64)
    p.write_bytes(m.packed(report())+b" ")
    with pytest.raises(ValueError):r.read(p,"123",H,S,m.digest(p))
    with pytest.raises(ValueError):r.read(p,"124",H,S,m.digest(p))
    with pytest.raises(OSError):r.read(tmp_path/"missing","123",H,S,m.digest(p))
def test_symlink_not_material(tmp_path):
    a=tmp_path/"outer";a.mkdir();item=a/"x";item.write_bytes(b"abc");(a/"another").symlink_to(item)
    with pytest.raises(ValueError):m.inventory(a)
def test_closed_wheel_set_matches_target_markers():
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.markers import default_environment
    from packaging.tags import cpython_tags,compatible_tags
    from packaging.utils import canonicalize_name as cn,parse_wheel_filename
    from packaging.version import Version
    d=json.loads((m.HERE/"wheels.json").read_bytes());lookup={x["name"]:x["version"] for x in d}
    assert len(d)==len(lookup)==25
    tags=set(cpython_tags((3,14),abis=["cp314"],platforms=["win_amd64"]))|set(compatible_tags((3,14),interpreter="cp314",platforms=["win_amd64"]))
    wanted={"fastapi","pydantic","uvicorn","tzdata","psutil","httpx2","pytest"}
    for row in d:
        name,v,_,wt=parse_wheel_filename(row["filename"]);assert name==row["name"] and v==Version(row["version"]) and tags&wt
        for dep in row["requires"]:
            req=Requirement(dep);target=cn(req.name);assert Version(lookup[target]) in req.specifier;wanted.add(target)
    assert wanted==lookup.keys()
def test_failed_double_unpack_never_starts_runtime(tmp_path,monkeypatch):
    calls=[]
    monkeypatch.setattr(m,"fetch",lambda *a,**k:calls.append("fetch"))
    monkeypatch.setattr(m,"plain",lambda *args:None)
    monkeypatch.setattr(m,"command",lambda a,**kw:{k:"t" for k in ("root","tsa_root","signer","tsa","utc")})
    monkeypatch.setenv("ProgramFiles",str(tmp_path))
    monkeypatch.setattr(m,"unpack_wix",lambda *args:"dark")
    monkeypatch.setattr(m,"reconstruct",lambda *args:(tmp_path,{str(args[-1]):1}))
    monkeypatch.setattr(h,"layer",lambda *args:pytest.fail("must not execute wheel layer"))
    with pytest.raises(ValueError,match="extraction disagreement"):h.run_probe(tmp_path,("123",H,S))
def test_trust_failure_before_extraction(tmp_path,monkeypatch):
    seen=[];monkeypatch.setattr(m,"fetch",lambda url,*a,**kw:seen.append(url))
    monkeypatch.setattr(m,"command",lambda *a,**k:(_ for _ in ()).throw(ValueError("sigstore unavailable")))
    with pytest.raises(ValueError):h.run_probe(tmp_path,("123",H,S))
    assert m.WIX_URL not in seen

def test_use_actual_merged_private_creation_fixture():
    runtime=(m.HERE/"runtime.py").read_text()
    assert "first_owned_instance(tmp,MonkeyPatch())" in runtime and "prepare_disposable_db" not in runtime
    assert "Microsoft Identity Verification Root Certificate Authority 2020" in (m.HERE/"trust.ps1").read_text()
    assert report()["root"] in (m.HERE/"trust.ps1").read_text()

def test_nullable_media_only_when_no_persisted_file_on_that_disk():
    x=sample();a=records(x,"media")[0];a.update(last=0,cabinet=None)
    add(x,"media",dict(disk=2,last=1,cabinet="#embedded"))
    assert m.paths(x)=={"_a.py":("Lib/alpha.py",3)}
    a["last"]=1
    with pytest.raises(ValueError,match="null cabinet covers persisted"):m.paths(x)

@pytest.mark.parametrize("bad",[None,[],[None],["#cab"],"cab",{"disk":1,"last":1},True])
def test_null_row_is_not_nullable_cabinet(bad):
    x=sample();records(x,"media")[0]=bad
    with pytest.raises(ValueError,match="malformed MSI media row"):m.paths(x)

@pytest.mark.parametrize("field",["dirs","components","files","media"])
@pytest.mark.parametrize("bad",[None,{"count":1,"rows":{}},{"count":True,"rows":[None]},{"count":2,"rows":[None]}])
def test_invalid_or_flattened_projection(field,bad):
    x=sample();x[field]=bad
    with pytest.raises(ValueError):m.paths(x)

@pytest.mark.parametrize("field,val",[("disk",True),("disk",0),("disk",2),("last","1"),("last",-1),("last",0),("cabinet",""),("cabinet","#"),("cabinet",7),("cabinet","file.cab")])
def test_bad_media_interval_and_cabinet(field,val):
    x=sample();records(x,"media")[0][field]=val
    with pytest.raises(ValueError):m.paths(x)

@pytest.mark.parametrize("sequence,attr",[(True,None),(0,None),(-1,None),("1",None),(32768,None),(1,True),(1,8192)])
def test_noncovered_sequence_or_loose_file(sequence,attr):
    x=sample();records(x,"files")[0].update(sequence=sequence,attributes=attr)
    with pytest.raises(ValueError):m.paths(x)

def test_disk_coverage_order_and_uniqueness():
    x=sample();add(x,"files",dict(id="x",component="c",name="beta.py",size=1,sequence=2,attributes=0))
    add(x,"media",dict(disk=2,last=2,cabinet="#cab2"))
    assert len(m.paths(x))==2
    for f in [lambda y:records(y,"media")[1].update(disk=1),lambda y:records(y,"media")[1].update(last=0),
              lambda y:records(y,"media")[1].update(cabinet="#CAB1"),lambda y:records(y,"files")[1].update(sequence=1),
              lambda y:records(y,"files")[1].update(sequence=3)]:
        y=copy.deepcopy(x);f(y)
        with pytest.raises(ValueError):m.paths(y)

def test_real_reader_control_cannot_substitute_for_a_package(tmp_path,monkeypatch):
    from .test_reader import fixture
    x=fixture()
    monkeypatch.setattr(m,"command",lambda *a,**kw:None)
    monkeypatch.setattr(m.nr,"real_fixture",lambda *args:x)
    monkeypatch.setattr(m,"plain",lambda *a,**kw:None)
    monkeypatch.setenv("ProgramFiles",str(tmp_path));monkeypatch.setenv("RUNNER_TEMP",str(tmp_path))
    m.reader_control(tmp_path)
    with pytest.raises(FileExistsError):m.reader_control(tmp_path)
    # Exactly this fixture assertion is not a qualification or a valid public receipt.
    with pytest.raises((ValueError,KeyError)):r.sealed(x,"123",H,S)
