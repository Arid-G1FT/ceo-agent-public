"""One-shot public hosted experiment only. This module never enrolls a host."""
import hashlib,json,os,re,subprocess,sys,tempfile,zipfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from . import material as m
from . import report as rpt
ROOT=m.HERE.parents[1]
OWNER="Arid-G1FT";REPO=OWNER+"/ceo-agent-public";OWNERID="172525650";REPOID="1507214110"
FLOW=".github/workflows/psf314-probe.yml";PREFIX="ops/psf-qualify-31411/"
def context(env,event,checked):
    head=env.get("GITHUB_SHA","");run=env.get("GITHUB_RUN_ID","");source=env.get("CEO_PSF_SOURCE","");ref="refs/heads/"+PREFIX+head
    fixed={"RUNNER_OS":"Windows","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_ARCH":"X64","GITHUB_ACTIONS":"true",
        "GITHUB_REPOSITORY":REPO,"GITHUB_REPOSITORY_ID":REPOID,"GITHUB_REPOSITORY_OWNER_ID":OWNERID,"GITHUB_ACTOR_ID":OWNERID,
        "GITHUB_ACTOR":OWNER,"GITHUB_TRIGGERING_ACTOR":OWNER,"GITHUB_REF_TYPE":"branch","GITHUB_REF":ref,"GITHUB_EVENT_NAME":"push",
        "GITHUB_RUN_ATTEMPT":"1","GITHUB_WORKFLOW_SHA":head,"GITHUB_WORKFLOW_REF":REPO+"/"+FLOW+"@"+ref}
    m.need(all(env.get(k)==v for k,v in fixed.items()) and re.fullmatch("[0-9a-f]{40}",head) and
           re.fullmatch("[0-9a-f]{40}",source) and source==checked and re.fullmatch("[1-9][0-9]{0,18}",run),"untrusted runner/source")
    repo=event["repository"];actor=event["sender"]
    m.need(repo["id"]==int(REPOID) and repo["full_name"]==REPO and repo["owner"]["id"]==int(OWNERID) and repo["fork"] is False and repo["private"] is False and
        actor["id"]==int(OWNERID) and actor["login"]==OWNER and actor["type"]=="User" and event["created"] is True and event["deleted"] is False and event["forced"] is False and
        event["before"]=="0"*40 and event["after"]==head and event["ref"]==ref,"not new owner branch")
    return run,head,source
def layer(runtime,wheels,work,before):
    rows=json.loads(wheels.read_text());names=set();added={};seen={k.casefold() for k in before}
    target=runtime/"Lib"/"site-packages";target.mkdir(exist_ok=True)
    for row in rows:
        name=row["name"];m.need(name not in names,"duplicate release");names.add(name)
        leaf=m.component(row["filename"]);url=urlsplit(row["url"])
        m.need(leaf.endswith(".whl") and url.scheme=="https" and url.netloc=="files.pythonhosted.org" and
               url.path.startswith("/packages/") and url.path.endswith("/"+leaf) and not url.query and not url.fragment and
               type(row["size"]) is int and 0<row["size"]<=25_000_000 and re.fullmatch("[a-f0-9]{64}",row["sha256"]),"invalid locked wheel")
        wheel=work/leaf;m.fetch(row["url"],row["size"],row["sha256"],wheel)
        with zipfile.ZipFile(wheel) as z:
            total=0;members=set()
            for info in z.infolist():
                n=info.filename.rstrip("/");parts=n.split("/")
                m.need(0<len(parts)<=24 and all(m.component(p) for p in parts) and n.casefold() not in members,"invalid wheel member")
                members.add(n.casefold());total+=info.file_size
                m.need(len(members)<10000 and info.file_size<40_000_000 and total<=90_000_000 and
                       (info.external_attr>>16)&0o170000 in (0,0o100000,0o040000),"wheel size/type limit")
                m.need(not parts[0].lower().endswith(".data") and not n.lower().endswith(".pth") and
                       parts[0].lower() not in ("sitecustomize.py","usercustomize.py"),"unsupported relocated/startup wheel")
                dest=target.joinpath(*parts);rel=dest.relative_to(runtime).as_posix()
                if info.is_dir():dest.mkdir(exist_ok=True,parents=True);continue
                m.need(rel.casefold() not in seen,"wheel collides with base/other wheel");seen.add(rel.casefold())
                dest.parent.mkdir(exist_ok=True,parents=True)
                with z.open(info) as src,dest.open("xb") as dst:
                    while b:=src.read(1024*1024):dst.write(b)
                added[rel]=(info.file_size,m.digest(dest))
    m.need(m.inventory(runtime)=={**before,**added},"scope changed beyond exact signed base and locked wheels")
    return len(rows),added
def run_probe(work,origin):
    run,head,source=origin
    exe=work/"python-3.14.11-amd64.exe";sig=work/"release.sigstore";cos=work/"cosign.exe";wz=work/"wix.zip"
    m.fetch(m.EXE,m.EXE_SIZE,m.EXE_SHA,exe);m.fetch(m.EXE+".sigstore",6942,None,sig)
    m.fetch(m.COS_URL,193268736,m.COS_SHA,cos,github=True)
    m.command([cos,"verify-blob","--bundle",sig,"--certificate-identity","hugo@python.org",
               "--certificate-oidc-issuer","https://github.com/login/oauth",exe],cwd=work,timeout=150)
    pwsh=Path(os.environ["ProgramFiles"])/"PowerShell"/"7"/"pwsh.exe";m.plain(pwsh)
    trust=m.command([pwsh,"-NoProfile","-NonInteractive","-File",m.HERE/"trust.ps1",exe],output=True)
    m.need(type(trust) is dict and set(trust)=={"signer","tsa","root","tsa_root","utc"},"native proof absent")
    m.fetch(m.WIX_URL,41297555,m.WIX_SHA,wz,github=True);dark=m.unpack_wix(wz,work/"wix")
    a,am=m.reconstruct(exe,dark,pwsh,work/"one");_,bm=m.reconstruct(exe,dark,pwsh,work/"two")
    m.need(am==bm,"complete extraction disagreement")
    wheels=m.HERE/"wheels.json";count,added=layer(a,wheels,work,am);py=a/"python.exe"
    fixture=work/"private";fixture.mkdir()
    facts=m.command([py,"-I","-B",m.HERE/"runtime.py",fixture],cwd=fixture,output=True)
    m.need(type(facts) is dict and type(facts.get("direct")) is bool and type(facts.get("human_consent")) is bool and type(facts.get("paired_listeners")) is int and facts=={"native_modules":facts.get("native_modules"),"paired_listeners":2,"authority":"NONE","direct":True,"human_consent":False},"native witness failed")
    # Explicit node ID and real outcome; a skip, deselection or empty session cannot count.
    node="tests/addendum/test_greenfield_launcher.py::test_windows_exe_and_script_are_pinned_without_write_or_delete"
    xml=work/"pytest.xml"
    t="import sys;sys.path.insert(0,sys.argv[1]);import pytest;raise SystemExit(pytest.main(sys.argv[2:]))"
    m.command([py,"-I","-B","-c",t,ROOT,"-p","no:cacheprovider","-q",node,"--junitxml",xml],cwd=ROOT,timeout=90)
    cases=ET.parse(xml).findall(".//testcase")
    m.need(len(cases)==1 and cases[0].get("name")==node.split("::")[1] and
           all(cases[0].find(k) is None for k in ("skipped","failure","error")),"native pinning check did not run")
    m.need(m.inventory(a)=={**am,**added},"runtime changed during smoke")
    sha=lambda obj:hashlib.sha256(m.packed(obj)).hexdigest()
    return {"format":1,"status":"REVIEW_REQUIRED","version":"3.14.11","scope":"HOSTED_EXTRACTED_DIRECT_ONLY",
        "run":run,"head":head,"source":source,"exe_sha256":m.EXE_SHA,"identity":"hugo@python.org","issuer":"https://github.com/login/oauth",
        "authority":"NONE","consent":False,"paid":False,"extract_passes":2,"paired_listeners":2,"test_passed":2,
        "runtime_sha256":sha(am),"wheels_lock_sha256":m.digest(wheels),"wheel_layer_sha256":sha(added),
        "sigstore_sha256":m.digest(sig),"files":len(am),"wheels":count,"native_modules":facts["native_modules"],"keys":{k:am[k][1] for k in m.KEYS},**trust}
def main(argv):
    checked=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    origin=context(os.environ,json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")),checked)
    tmp=Path(os.environ["RUNNER_TEMP"]);m.need(tmp.resolve(strict=True)==tmp and not tmp.is_relative_to(ROOT),"nonisolated temporary root")
    path=tmp/"ceo-psf314-qualification.json";m.need(os.name=="nt","Windows only")
    if not argv:
        m.need(not os.path.lexists(path),"stale candidate")
        # Keep disposable files on the ephemeral runner only; never delete a preexisting location.
        work=Path(tempfile.mkdtemp(prefix="psf314-",dir=tmp));m.reader_control(work);result=run_probe(work,origin);rpt.sealed(result,*origin)
        data=m.packed(result);rpt.atomic(path,data);h=hashlib.sha256(data).hexdigest()
    else:
        m.need(argv==["--check"] and os.environ["CEO_EXPECTED_RUN"]==origin[0] and os.environ["CEO_EXPECTED_HEAD"]==origin[1],"origin changed")
        h=os.environ["CEO_EXPECTED_DIGEST"]
    rpt.read(path,*origin,h)
    with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as out:out.write("digest="+h+"\nrun="+origin[0]+"\nhead="+origin[1]+"\n")
if __name__=="__main__":main(sys.argv[1:])
