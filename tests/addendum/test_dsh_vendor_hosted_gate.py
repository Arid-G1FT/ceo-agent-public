from copy import deepcopy
import base64
import json
from types import SimpleNamespace
import pytest
from evaluation.dsh_vendor import hosted as h, qualify as q

SHA="a"*40;SRC="b"*40;REF=h.PREFIX+SHA
ENV={"GITHUB_SHA":SHA,"GITHUB_ACTIONS":"true","RUNNER_OS":"Windows","RUNNER_ENVIRONMENT":"github-hosted",
     "GITHUB_REPOSITORY":h.REPO,"GITHUB_REPOSITORY_ID":h.REPO_ID,"GITHUB_REPOSITORY_OWNER_ID":h.OWNER_ID,
     "GITHUB_ACTOR_ID":h.OWNER_ID,"GITHUB_ACTOR":h.OWNER,"GITHUB_TRIGGERING_ACTOR":h.OWNER,
     "GITHUB_REF":REF,"GITHUB_REF_TYPE":"branch","GITHUB_EVENT_NAME":"push","GITHUB_RUN_ATTEMPT":"1","GITHUB_RUN_ID":"123",
     "GITHUB_WORKFLOW_REF":f"{h.REPO}/{h.WORKFLOW}@{REF}","GITHUB_WORKFLOW_SHA":SHA,
     "CEO_REVIEWED_VENDOR_SOURCE":SRC}
EVENT={"repository":{"id":int(h.REPO_ID),"full_name":h.REPO,"fork":False,"private":False,"owner":{"id":int(h.OWNER_ID)}},
       "sender":{"login":h.OWNER,"id":int(h.OWNER_ID),"type":"User"},"before":"0"*40,"after":SHA,"ref":REF,
       "created":True,"deleted":False,"forced":False}

@pytest.mark.parametrize(("key","bad"),[("GITHUB_SHA","1"*40),("RUNNER_ENVIRONMENT","self-hosted"),
    ("GITHUB_EVENT_NAME","pull_request"),("GITHUB_EVENT_NAME","workflow_dispatch"),("GITHUB_EVENT_NAME","schedule"),
    ("GITHUB_EVENT_NAME","pull_request_target"),("GITHUB_REF","refs/heads/main"),("GITHUB_WORKFLOW_SHA","0"*40),
    ("GITHUB_ACTOR_ID","1"),("GITHUB_TRIGGERING_ACTOR","other"),("GITHUB_RUN_ATTEMPT","2"),
    ("GITHUB_REPOSITORY_ID","1"),("GITHUB_REPOSITORY_OWNER_ID","2"),("CEO_REVIEWED_VENDOR_SOURCE","a"*40)])
def test_wrong_context_never_opens_vendor_or_writes_report(tmp_path,monkeypatch,key,bad):
    monkeypatch.setattr(q,"_inspect",lambda:pytest.fail("no network or model"))
    with pytest.raises(q.Stop):h.perform({**ENV,key:bad},EVENT,SRC,tmp_path/h.OUTPUT)
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize(("key","bad"),[("created",False),("deleted",True),("forced",True),("before","1"*40),
    ("after","1"*40),("ref","refs/tags/anything"),("sender",{"login":h.OWNER,"id":1,"type":"User"}),
    ("repository",{**EVENT["repository"],"fork":True}),("repository",{**EVENT["repository"],"private":True})])
def test_no_branch_update_fork_tag_or_ambiguous_creation(key,bad):
    with pytest.raises(q.Stop):h.context(ENV,{**EVENT,key:bad},SRC)


def synth():
    return {"status":"REVIEW_REQUIRED","new_grant":False,"version":q.VERSION,"source":q.SOURCE,"size":q.SIZE,
            "sha512":base64.b64decode(q.SHA512_B64).hex(),"unpacker_source":q.SEVEN,"unpacker_sha256":"2"*64,
            "issuer_evidence":{"trust":"windows_authenticode","registered_org":"91330105MACPN4X08Y",
             "revocation":"signer_and_tsa_online_policy","timestamp":"signtool_all_tw","signer_sha256":"4"*64,"tsa_sha256":"5"*64,
             "diagnostic":"do-not-share"},"members_sha256":{k:"3"*64 for k in q.MEMBERS},"extra":"do-not-share"}

@pytest.mark.parametrize("kind",["success","blocked","exception","malformed","extra_member","unsettled_signer"])
def test_tiny_sanitized_current_report_or_no_upload_receipt(tmp_path,monkeypatch,kind):
    calls=[];emitted=[]
    def probe():
        calls.append(1);r=synth()
        if kind=="blocked":raise q.Stop("do-not-share")
        if kind=="exception":raise OSError("do-not-share")
        if kind=="malformed":r["size"]=0
        if kind=="extra_member":r["members_sha256"]["do-not-share"]="a"*64
        if kind=="unsettled_signer":r["issuer_evidence"]["revocation"]="unknown"
        return r
    monkeypatch.setattr(q,"_inspect",probe)
    dest=tmp_path/h.OUTPUT
    if kind not in ("success","blocked"):
        with pytest.raises((q.Stop,OSError)):
            h.perform(ENV,EVENT,SRC,dest,emit=emitted.append)
        assert emitted==[] and list(tmp_path.iterdir())==[] and calls==[1]
        return
    assert h.perform(ENV,EVENT,SRC,dest,emit=emitted.append)==(0 if kind=="success" else 1)
    j=json.loads(dest.read_bytes());assert "do-not-share" not in dest.read_text() and dest.stat().st_size<=4096
    assert j["origin"]["workflow_commit"]==SHA and j["origin"]["probe_source_commit"]==SRC and not j["result"]["new_grant"]
    assert len(emitted)==1 and emitted[0]["status"]==j["result"]["status"]==("REVIEW_REQUIRED" if kind=="success" else "BLOCKED")
    h.readback(dest,h.context(ENV,EVENT,SRC),emitted[0])
    assert [p.name for p in tmp_path.iterdir()]==[h.OUTPUT]
    with pytest.raises(q.Stop):h.perform(ENV,EVENT,SRC,dest,emit=emitted.append)
    assert calls==[1] and len(emitted)==1


@pytest.mark.parametrize("kind",["stale","race","write_error","partial","readback_error"])
def test_publisher_failure_never_emits_receipt(tmp_path,monkeypatch,kind):
    dest=tmp_path/h.OUTPUT;out=[];calls=[]
    def probe():
        calls.append(1)
        if kind=="race":dest.write_text("other")
        return synth()
    monkeypatch.setattr(q,"_inspect",probe)
    if kind=="stale":dest.write_text("old")
    if kind=="write_error":monkeypatch.setattr(h.os,"fsync",lambda *_: (_ for _ in ()).throw(OSError()))
    if kind=="readback_error":monkeypatch.setattr(h,"readback",lambda *_: (_ for _ in ()).throw(OSError()))
    if kind=="partial":monkeypatch.setattr(h,"publish",lambda dest,data:dest.write_bytes(data[:-1]))
    with pytest.raises((OSError,q.Stop)):
        h.perform(ENV,EVENT,SRC,dest,emit=out.append)
    assert out==[] and not list(tmp_path.glob(".ceo-report-*"))
    if kind=="stale":assert calls==[] and dest.read_text()=="old"
    if kind=="race":assert dest.read_text()=="other"
    if kind=="write_error":assert not dest.exists()


@pytest.mark.parametrize("kind",["digest","run","sha","status","replacement","missing","oversize","unexpected_field","origin","multi_link"])
def test_workflow_recheck_rejects_unproven_path_or_bytes(tmp_path,monkeypatch,kind):
    import hashlib,os
    dest=tmp_path/h.OUTPUT;out=[]
    monkeypatch.setattr(q,"_inspect",synth)
    h.perform(ENV,EVENT,SRC,dest,emit=out.append)
    origin=h.context(ENV,EVENT,SRC);r=out[0]
    if kind in ("digest","run","sha","status"):r[kind]={"digest":"0"*64,"run":"2","sha":"0"*40,"status":"BLOCKED"}[kind]
    if kind=="replacement":dest.write_bytes(b"{}")
    if kind=="missing":dest.unlink()
    if kind=="oversize":dest.write_bytes(b"X"*4097)
    if kind in ("unexpected_field","origin"):
        j=json.loads(dest.read_bytes())
        if kind=="unexpected_field":j["unexpected"]="do-not-share"
        else:j["origin"]["run_id"]="2"
        dest.write_text(json.dumps(j,sort_keys=True));r["digest"]=hashlib.sha256(dest.read_bytes()).hexdigest()
    if kind=="multi_link":os.link(dest,tmp_path/"second")
    with pytest.raises((OSError,q.Stop,KeyError)):h.readback(dest,origin,r)


def test_optional_workflow_only_explicit_ref_and_small_public_proof():
    from pathlib import Path
    src=(Path(__file__).resolve().parents[2]/h.WORKFLOW).read_text()
    assert "on:\n  push:\n    branches:\n      - 'ops/dsh-qualify-v030rc5/*'" in src
    assert all(x not in src for x in ("workflow_dispatch:","pull_request:","pull_request_target:","tags:","secrets.","write-all","contents: write","id-token:","attestations:"))
    for expected in ("github.event.before == '"+("0"*40)+"'", "github.event.after == github.sha","github.event.forced == false",
                     "github.event.deleted == false","github.event.created == true","github.run_attempt == '1'",
                     "github.repository_id == '"+h.REPO_ID+"'", "github.actor_id == '"+h.OWNER_ID+"'",
                     "github.event.repository.fork == false","github.event.repository.private == false",
                     "github.ref_name == format('ops/dsh-qualify-v030rc5/{0}', github.sha)","timeout-minutes: 25",
                     "runs-on: windows-2025","persist-credentials: false","Previous qualification run; no replay"):
        assert expected in src
    pins=[ln.strip().split(": ",1)[1] for ln in src.splitlines() if ln.strip().startswith(("CEO_REVIEWED_VENDOR_SOURCE: ","ref: "))]
    assert len(pins)==2 and pins[0]==pins[1] and h.exact_sha(pins[0])
    assert "path: ${{ runner.temp }}/"+h.OUTPUT in src and src.count("actions/upload-artifact@")==1
    assert src.count("uses:")==2 and "actions/checkout@11d5960a326750d5838078e36cf38b85af677262" in src
    assert "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02" in src and "retention-days: 7" in src


def test_workflow_upload_requires_both_positive_current_run_receipts_and_fails_a_preserved_refusal():
    from pathlib import Path
    import yaml
    job=yaml.load((Path(__file__).resolve().parents[2]/h.WORKFLOW).read_text(),Loader=yaml.BaseLoader)["jobs"]["verify"]
    inspection,seal,upload,outcome=job["steps"][-4:]
    assert inspection["id"]=="inspection" and seal["id"]=="sealed" and "--check-report" in seal["run"]
    assert all("continue-on-error" not in x for x in (inspection,seal,upload,outcome))
    assert "if" not in seal  # no execution upon inspection failure
    for key in ("digest","run","sha","status"):
        assert seal["env"]["CEO_REPORT_"+key.upper()]=="${{ steps.inspection.outputs.report_"+key+" }}"
    assert " ".join(upload["if"].split())==(
        "success() && steps.inspection.outcome == 'success' && steps.sealed.outcome == 'success' && "
        "steps.sealed.outputs.report_run == github.run_id && steps.sealed.outputs.report_sha == github.sha && "
        "steps.sealed.outputs.report_digest != '' && steps.sealed.outputs.report_digest == steps.inspection.outputs.report_digest && "
        "(steps.sealed.outputs.report_status == 'REVIEW_REQUIRED' || steps.sealed.outputs.report_status == 'BLOCKED')")
    assert upload["with"]["if-no-files-found"]=="error" and upload["with"]["path"]=='${{ runner.temp }}/'+h.OUTPUT
    assert upload["id"]=="artifact" and outcome["if"]=="${{ !cancelled() }}"
    assert outcome["env"]=={"INSPECTED":"${{ steps.inspection.outcome }}","SEALED":"${{ steps.sealed.outcome }}",
                            "UPLOADED":"${{ steps.artifact.outcome }}","STATUS":"${{ steps.sealed.outputs.report_status }}"}
    assert all(("$env:"+k+" -cne '"+expected+"'") in outcome["run"] for k,expected in
               (("INSPECTED","success"),("SEALED","success"),("UPLOADED","success"),("STATUS","REVIEW_REQUIRED")))
    assert "{ exit 1 }" in outcome["run"]
