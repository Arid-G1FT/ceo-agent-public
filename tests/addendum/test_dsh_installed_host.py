"""Inert archive and owner-seal fixtures only; no real Windows owner or provider."""
import hashlib
import json
import struct
from contextlib import contextmanager, ExitStack
from pathlib import Path

import pytest

from scripts import dsh_installed_host as host, dsh_greenfield_profile as profile, dsh_release_material as material, dsh_enroll_release as cli
from services.control_plane import owner_runtime, windows_consent
from services.control_plane.dsh_cold_scope import Ineligible

REAL_VENDOR_RESOURCE = host._windows_vendor_resource


def sha(data):
    return hashlib.sha256(data).hexdigest()


def integrity(data):
    size=4
    return {"algorithm":"SHA256","hash":sha(data),"blockSize":size,
            "blocks":[sha(data[j:j+size]) for j in range(0,len(data),size)] or [sha(b"")]}


def fixture_archive(tmp_path, *, fault=None):
    tmp_path.mkdir(parents=True,exist_ok=True)
    program=tmp_path/"DeepSeek Harness.exe";program.write_bytes(b"inert executable")
    archive=tmp_path/"resources/app.asar";archive.parent.mkdir()
    root={"files":{}};payload=bytearray()
    def add(name,data,unpacked=False):
        nodes=root["files"];parts=name.split("/")
        for part in parts[:-1]:nodes=nodes.setdefault(part,{"files":{}})["files"]
        entry={"size":len(data),"integrity":integrity(data)}
        if unpacked:
            entry["unpacked"]=True
            p=Path(str(archive)+".unpacked").joinpath(*parts);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
        else:entry["offset"]=str(len(payload));payload.extend(data)
        nodes[parts[-1]]=entry
    for package in host.PACKAGES:
        add(host.SDK+package+"/package.json",json.dumps({"name":"@deepseek-ai/"+package,"version":host.VERSION}).encode())
    for name in host.REQUIRED:add(name,b"inert-code")
    add("zero",b"")
    add("native/example.node",b"inert-native-code",True)
    add("native/zero",b"",True)
    if fault=="link":root["files"]["link"]={"link":"../outside"}
    if fault=="mixed-dir":root["files"]["bad"]={"files":{},"link":"../outside"}
    if fault=="invalid-unpacked":root["files"]["bad"]={"files":{},"unpacked":"true"}
    if fault=="reserved":add("CON.txt",b"reserved")
    if fault=="case":add("Zero",b"duplicate")
    if fault=="unicode":add("e\u0301",b"noncanonical")
    if fault in {"alias","overlap"}:
        def node_at(name):
            nodes=root["files"]
            parts=name.split("/")
            for part in parts[:-1]:nodes=nodes[part]["files"]
            return nodes[parts[-1]]
        first=node_at(host.REQUIRED[0]);second=node_at(host.REQUIRED[1])
        start=int(first["offset"])+(fault=="overlap")
        second["offset"]=str(start);second["integrity"]=integrity(bytes(payload[start:start+second["size"]]))
    raw=json.dumps(root,separators=(",",":")).encode()
    padding=b"\0"*((-len(raw))%4)
    header=struct.pack("<II",4+len(raw)+len(padding),len(raw))+raw+padding
    archive.write_bytes(struct.pack("<II",4,len(header))+header+payload)
    resource=json.dumps([{"file":"resources\\app.asar","alg":"SHA256","value":sha(raw)}]).encode()
    for name in host.DATA_FILES:(tmp_path/name).write_bytes(name.encode())
    dll=tmp_path/"chrome_elf.dll";dll.write_bytes(b"inert signed adjacent code")
    return program,archive,resource


@pytest.fixture
def inert(tmp_path,monkeypatch):
    program,archive,resource=fixture_archive(tmp_path)
    checked=[]
    @contextmanager
    def pinned(path,expected):
        def verify():
            assert path.is_file()
            if sha(path.read_bytes())!=expected:raise Ineligible("retained bytes changed")
        verify();checked.append(path.name)
        yield verify
        verify()
    monkeypatch.setattr(host,"pinned_read",pinned)
    monkeypatch.setattr(host,"_windows_vendor_resource",lambda p:("a"*40,resource))
    monkeypatch.setattr(host,"_windows_signature",lambda p:{"kind":"Authenticode","name":host.VENDOR,"thumbprint":"b"*40,"legalSubject":"CN="+host.VENDOR+"\nO="+host.VENDOR})
    return program,archive,resource,checked


def test_signed_archive_and_external_pins_are_diagnostic_only(inert):
    p,a,r,checked=inert
    with host.installed_host_scope(p) as (evidence,verify):
        assert evidence["authority"]=="NONE" and evidence["packed_content_verified"]
        assert evidence["unpacked_entries"]==2 and evidence["links"]==0
        assert set(host.DATA_FILES)==set(evidence["owner_selected_local_data"])
        assert set(evidence["signed_adjacent_code"])=={"chrome_elf.dll"}
    with host.installed_host_scope(p,evidence) as (later,verify):assert later==evidence
    assert "example.node" in checked and "icudtl.dat" in checked


@pytest.mark.parametrize("fault",["header","packed","unpacked","extra","unknown-module","unsigned","resource","wrong-path","linked"])
def test_no_authority_or_inspection_on_damaged_or_unproven_vendor_bytes(inert,monkeypatch,fault,tmp_path):
    p,a,r,_=inert
    if fault=="header":
        raw=bytearray(a.read_bytes());raw[24]^=1;a.write_bytes(raw)
    elif fault=="packed":
        raw=bytearray(a.read_bytes());raw[-1]^=1;a.write_bytes(raw)
    elif fault=="unpacked":(Path(str(a)+".unpacked")/"native/example.node").write_bytes(b"inert-native-codf")
    elif fault=="extra":(Path(str(a)+".unpacked")/"extra.node").write_bytes(b"extra")
    elif fault=="unknown-module":(p.parent/"stranger.node").write_bytes(b"unknown")
    elif fault=="unsigned":monkeypatch.setattr(host,"_windows_signature",lambda p:{"name":"Unknown publisher","thumbprint":"b"*40})
    elif fault=="resource":monkeypatch.setattr(host,"_windows_vendor_resource",lambda p:("a"*40,b"[]"))
    elif fault=="wrong-path":p=p.with_name("other.exe");p.write_bytes(b"other")
    elif fault=="linked":
        p,a,r=fixture_archive(tmp_path/"linked",fault="link")
        monkeypatch.setattr(host,"_windows_vendor_resource",lambda _: ("a"*40,r))
    with pytest.raises((Ineligible,ValueError,FileNotFoundError)):
        with host.installed_host_scope(p):pytest.fail("damaged material accepted")


def test_drift_in_owner_selected_startup_data_is_not_vendor_proof(inert):
    p,a,r,_=inert
    with host.installed_host_scope(p) as (evidence,verify):pass
    (p.parent/"icudtl.dat").write_bytes(b"modified local data")
    with pytest.raises(Ineligible):
        with host.installed_host_scope(p,evidence):pytest.fail("stale selection accepted")


@pytest.mark.parametrize("fault",["alias","overlap","mixed-dir","invalid-unpacked","reserved","case","unicode"])
def test_signed_but_ambiguous_archive_is_rejected(tmp_path,fault):
    p,a,r=fixture_archive(tmp_path,fault=fault)
    with pytest.raises(Ineligible):host.verify_archive(a,host.header_ref(r))


def test_legal_subject_is_not_just_a_matching_common_name():
    with pytest.raises(Ineligible):host._legal_subject({"legalSubject":"CN="+host.VENDOR+"\nO=Other legal entity"},host.VENDOR)
    assert host._legal_subject({"legalSubject":"CN="+host.VENDOR+"\nO="+host.VENDOR},host.VENDOR)==host.VENDOR


@pytest.fixture
def installed_case(inert,tmp_path,monkeypatch):
    p,a,r,_=inert
    root=tmp_path/"release";root.mkdir();presenter=root/material.PRESENTER;presenter.parent.mkdir();presenter.write_bytes(b"synthetic presenter")
    inventory={"files":{material.PRESENTER:sha(presenter.read_bytes())}}
    staged=tmp_path/"desktop-material.json";staged.write_bytes(material.encoded(inventory));build="a"*40
    cred=tmp_path/"credentials";cred.mkdir()
    fake_python=tmp_path/"python.exe";fake_python.write_bytes(b"synthetic interpreter")
    interp={"interpreter":{"path":str(fake_python),"sha256":sha(fake_python.read_bytes()),"signer":"c"*40}}
    @contextmanager
    def interpreter_scope(expected=None):
        def verify():assert sha(fake_python.read_bytes())==interp["interpreter"]["sha256"]
        if expected is not None and expected!=interp:raise Ineligible("wrong interpreter evidence")
        verify();yield interp,verify;verify()
    monkeypatch.setattr(host,"current_interpreter_scope",interpreter_scope)
    monkeypatch.setattr(cli,"pinned_read",host.pinned_read)
    monkeypatch.setattr(cli.local_kernel,"ROOT",root)
    monkeypatch.setattr(cli.local_kernel,"verify_release",lambda *a:None)
    monkeypatch.setattr(material,"head",lambda *_:build)
    monkeypatch.setattr(material,"inventory",lambda *a:inventory)
    seen=[]
    monkeypatch.setattr(cli,"_attest",lambda path,rev:seen.append((path,rev)))
    monkeypatch.setattr(cli,"_catalog",lambda *a:pytest.fail("installed host must not require machine-wide vendor catalog"))
    monkeypatch.setattr(profile,"verify_files",lambda cfg,presenter:None)
    monkeypatch.setattr(profile,"_path",lambda k:tmp_path/"profiles"/k/"profile.dpapi")
    monkeypatch.setattr(owner_runtime,"_private_dir",lambda p:p.mkdir(parents=True))
    monkeypatch.setattr(owner_runtime,"_crypt",lambda b,**kw:b)
    prompts=[]
    monkeypatch.setattr(windows_consent,"request",lambda *args:prompts.append(args))
    def run(commit=False,**kwargs):return cli._run(build,staged,None,p,commit,installed=True,credential_home=cred,**kwargs)
    return run,p,build,prompts,seen,tmp_path


def test_real_enrollment_entry_attests_then_owner_selects_without_scope(installed_case,monkeypatch):
    run,p,build,prompts,seen,tmp=installed_case
    assert run()=={"status":"VERIFIED_INSTALLED_HOST_MATERIAL_ONLY","project_created":False,"authority":"NONE"}
    assert len(seen)==1 and not prompts and not (tmp/"profiles").exists()
    with pytest.raises(TypeError):run(True,installed_evidence={"forged":True})
    result=run(True);key=result["enrollment"]
    receipt=json.loads(profile._path(key).read_bytes())
    assert receipt["kind"]==profile.INSTALLED_KIND and receipt["authority"]=="NONE" and len(seen)==2
    assert len(prompts)==1 and "L1" in prompts[0][1]
    assert not any(k in receipt for k in ("project","scope","grant","funding","seat"))
    with ExitStack() as stack:assert profile.load(key,build,retain=stack)==receipt["installation"]
    with pytest.raises(Ineligible):profile.load(key,"b"*40)
    monkeypatch.setattr(windows_consent,"request",lambda *args:(_ for _ in ()).throw(Ineligible("cancelled")))
    before=list((tmp/"profiles").iterdir())
    with pytest.raises(Ineligible):run(True)
    assert list((tmp/"profiles").iterdir())==before
    (p.parent/"resources.pak").write_bytes(b"tampered")
    with pytest.raises(Ineligible):profile.load(key,build)


@pytest.mark.parametrize("fault",["unattested","late-unpacked","late-dll"])
def test_attestation_and_reobserved_directory_are_before_retained_receipt(installed_case,monkeypatch,fault):
    run,p,build,prompts,seen,tmp=installed_case
    if fault=="unattested":monkeypatch.setattr(cli,"_attest",lambda *a:(_ for _ in ()).throw(Ineligible("unattested")))
    else:
        def prompt(*args):
            prompts.append(args)
            path=Path(str(p.parent/"resources/app.asar")+".unpacked")/"late.node" if fault=="late-unpacked" else p.parent/"late.dll"
            path.write_bytes(b"unknown")
        monkeypatch.setattr(windows_consent,"request",prompt)
    with pytest.raises(Ineligible):run(True)
    assert len(prompts)==(0 if fault=="unattested" else 1)
    assert not (tmp/"profiles").exists() or not list((tmp/"profiles").rglob("*.dpapi"))


def test_wrong_signer_rejected_before_any_resource_load(inert,monkeypatch):
    p,_,_,_=inert
    # Actual vendor-resource entry checks the OS signer before touching PE resources.
    monkeypatch.setattr(host,"_windows_vendor_resource",REAL_VENDOR_RESOURCE)
    monkeypatch.setattr(host,"_windows_signature",lambda p:{"kind":"Authenticode","name":"Impostor vendor","thumbprint":"b"*40})
    with pytest.raises(Ineligible,match="signer does not match"):
        with host.installed_host_scope(p):pytest.fail("wrong executable signer admitted")


def test_retained_source_rechecks_late_unknown_code_before_launch(installed_case):
    run,p,build,prompts,seen,tmp=installed_case
    key=run(True)["enrollment"]
    with ExitStack() as stack:
        checks=[]
        profile.load(key,build,retain=stack,native_checks=checks)
        assert len(checks)==2
        late=p.parent/"late.dll";late.write_bytes(b"unknown")
        with pytest.raises(Ineligible,match="late untracked"):checks[0]()
        late.unlink()


def test_cli_selects_installed_mode_without_catalog_and_cannot_combine(monkeypatch,tmp_path,capsys):
    import sys
    seen=[]
    monkeypatch.setattr(cli,"run",lambda **kwargs:seen.append(kwargs) or {"authority":"NONE"})
    base=["enroll","--build","a"*40,"--material",str(tmp_path/"material"),"--program",str(tmp_path/"program")]
    monkeypatch.setattr(sys,"argv",base+["--installed-host"])
    cli.main()
    assert seen[0]["installed"] is True and seen[0]["host"] is None and seen[0]["commit"] is False
    monkeypatch.setattr(sys,"argv",base+["--installed-host","--host","catalog-id"])
    with pytest.raises(SystemExit):cli.main()
    assert len(seen)==1


@pytest.mark.parametrize("fault",["missing-padding","nonzero-padding"])
def test_pickle_padding_is_canonical_even_when_signed_json_unchanged(tmp_path,fault):
    _,archive,resource=fixture_archive(tmp_path)
    data=archive.read_bytes();_,length,payload,n=struct.unpack_from("<IIII",data)
    raw=data[16:16+n];body=data[8+length:]
    # Whitespace within the signed JSON is legitimate; use a deterministic
    # 1 mod 4 string to test exactly three required Pickle padding bytes.
    raw+=b" "*((1-len(raw))%4);assert len(raw)%4==1
    new_reference=sha(raw)
    pad=b"" if fault=="missing-padding" else b"xyz"
    header=struct.pack("<II",4+len(raw)+len(pad),len(raw))+raw+pad
    archive.write_bytes(struct.pack("<II",4,len(header))+header+body)
    with pytest.raises(Ineligible,match="noncanonical ASAR header pickle"):
        host.verify_archive(archive,new_reference)
