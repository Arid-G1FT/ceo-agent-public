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

@pytest.mark.parametrize("kind",["success","exception","malformed","extra_member","unsettled_signer"])
def test_tiny_sanitized_report_only_and_no_repeat(tmp_path,monkeypatch,kind):
    calls=[]
    def probe():
        calls.append(1);r=synth()
        if kind=="exception":raise OSError("do-not-share")
        if kind=="malformed":r["size"]=0
        if kind=="extra_member":r["members_sha256"]["do-not-share"]="a"*64
        if kind=="unsettled_signer":r["issuer_evidence"]["revocation"]="unknown"
        return r
    monkeypatch.setattr(q,"_inspect",probe)
    dest=tmp_path/h.OUTPUT
    assert h.perform(ENV,EVENT,SRC,dest)==(0 if kind=="success" else 1)
    j=json.loads(dest.read_bytes());assert "do-not-share" not in dest.read_text() and dest.stat().st_size<4096
    assert j["origin"]["workflow_commit"]==SHA and j["origin"]["probe_source_commit"]==SRC and not j["result"]["new_grant"]
    assert j["result"]["status"]==("REVIEW_REQUIRED" if kind=="success" else "BLOCKED")
    assert [p.name for p in tmp_path.iterdir()]==[h.OUTPUT]
    with pytest.raises(q.Stop):h.perform(ENV,EVENT,SRC,dest)
    assert calls==[1]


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
