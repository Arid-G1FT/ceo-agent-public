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
    return dict(dirs=[["TARGETDIR","","SourceDir"],["InstallDirectory","TARGETDIR","."],["stdlib","InstallDirectory","LIB~1|Lib:src"]],
        components=[["c","stdlib"]],files=[["_a.py","c","ABC~1.PY|alpha.py","3"]],media=[["#cab1"]])
def test_file_map():
    assert m.paths(sample())=={"_a.py":("Lib/alpha.py",3)}
@pytest.mark.parametrize("path",["../x","a/b",r"a\b","C:target","a.","CON","nul.txt","foo ","A\x00","x|y"])
def test_safe_paths(path):
    with pytest.raises(ValueError):m.component(path)
@pytest.mark.parametrize("what",["external","cycle","foreign","duplicate","size","ambiguous","no-root","empty"])
def test_incomplete_embedded_tables(what):
    x=sample()
    if what=="external":x["media"]=[["network.cab"]]
    if what=="cycle":x["dirs"][-1][1]="stdlib"
    if what=="foreign":x["components"][0][1]="TARGETDIR"
    if what=="duplicate":x["files"].append(["b","c","ALPHA.PY","3"])
    if what=="size":x["files"][0][-1]="-1"
    if what=="ambiguous":x["dirs"].append(x["dirs"][-1])
    if what=="no-root":x["dirs"][1][1]="other"
    if what=="empty":x["files"]=[]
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
