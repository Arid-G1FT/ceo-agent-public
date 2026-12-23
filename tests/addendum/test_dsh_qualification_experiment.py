"""No network, Windows signer, installation or model. The experiment's control/data boundaries only."""
from pathlib import Path
import hashlib
import io
import json
import subprocess

import pytest
from evaluation.dsh_vendor import qualify as q


def listing(name="resources/app.asar",size="7",extra=""):
    return f"Path = {name}\nSize = {size}\nAttributes = A\n{extra}".encode()


@pytest.mark.parametrize("a",[
    listing("RESOURCES/APP.ASAR"),listing(size="-1"),listing(size="0"),listing(size="unchanged"),
    listing().replace(b"Attributes = A",b"Attributes = AL"),listing().replace(b"Attributes = A",b"Attributes = A_ lrwxrwxrwx"),
    listing(size="999"),listing(extra="Hard Link = abc\n"),listing(extra="Symbolic Link = other\n"),
    listing(extra="Folder = +\n"),listing(extra="Anti = +\n"),listing(extra="Alternate Stream = +\n"),
    listing()+b"\n"+listing(),listing()+b"Size = 9\n"])
def test_only_unique_literal_regular_selected_member(a):
    with pytest.raises(q.Stop):q.entry(a,"resources/app.asar",48)


def test_literal_member_len_and_bounded_writes(tmp_path,monkeypatch):
    assert q.entry(listing("resources\\app.asar"),"resources/app.asar",8)==7
    dst=io.BytesIO()
    with pytest.raises(q.Stop):q.copy_bounded(io.BytesIO(b"larger"),dst,5)
    assert not dst.getvalue()
    tool=tmp_path/"7zz";pkg=tmp_path/"distribution.exe";dest=tmp_path/"inert.bytes";calls=[]
    def run(args,out,limit,seconds,*,cwd):
        calls.append(args);b=listing() if args[1]=="l" else b"example";out.write(b);return len(b)
    monkeypatch.setattr(q,"proc_bytes",run)
    q.stream_member(tool,pkg,"resources/app.asar",4000,dest)
    assert calls[0][0]==calls[1][0]==tool and "-so" in calls[1] and "-spd" in calls[1]
    assert dest.read_bytes()==b"example" and not (tmp_path/"resources").exists()


def test_real_extractor_protocol_as_stdin_stdout_no_archive_path_writes(tmp_path):
    import sys
    out=io.BytesIO()
    assert q.proc_bytes([sys.executable,"-c","print('ok',end='')"],out,2,10,cwd=tmp_path)==2
    assert out.getvalue()==b"ok"


@pytest.mark.parametrize("fault",["valid","source","chain","unknown","tsa","signer","different","final_source","tool_change"])
def test_qualification_records_public_observations_only_and_never_grants(tmp_path,monkeypatch,fault):
    tool=tmp_path/"7zz.exe";tool.write_bytes(b"inert");pkg=tmp_path/"distribution.exe";pkg.write_bytes(b"inert")
    calls=[];checks=[]
    def package(p):
        checks.append(p);return fault!="source" and not(fault=="final_source" and len(checks)>1)
    monkeypatch.setattr(q,"package_ok",package)
    def trust(p):
        calls.append("trust")
        if fault=="chain":raise q.Stop("unverified Windows chain")
        return {"signer_sha256":"b"*64,"tsa_sha256":"c"*64 if fault!="tsa" else None,
                "registered_org":"91330105MACPN4X08Y" if fault!="signer" else "different",
                "trust":"windows_authenticode","revocation":"signer_and_tsa_online_policy" if fault!="unknown" else "unknown",
                "timestamp":"signtool_all_tw"}
    def one(t,p,w):
        calls.append(w.name)
        if fault=="tool_change":t.write_bytes(b"altered")
        return {n:hashlib.sha256((n+(w.name if fault=="different" else "")).encode()).hexdigest() for n in q.MEMBERS}
    monkeypatch.setattr(q,"one",one)
    if fault!="valid":
        with pytest.raises(q.Stop):q.capture(tool,pkg,tmp_path,trust)
        if fault in {"source","chain","unknown","tsa","signer"}:assert "round1" not in calls
        return
    r=q.capture(tool,pkg,tmp_path,trust);assert r["status"]=="REVIEW_REQUIRED" and r["new_grant"] is False
    assert calls==["trust","round1","round2"] and len(checks)==2
    assert str(tmp_path) not in json.dumps(r) and not list(tmp_path.glob("*.db"))


def test_experiment_has_no_default_job_or_user_machine_eligibility(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS",raising=False)
    with pytest.raises(q.Stop):q.main()
    wf=Path(__file__).resolve().parents[2]/".github/workflows"
    assert not any("evaluation.dsh_vendor.qualify" in p.read_text(encoding="utf8") for p in wf.glob("*"))
