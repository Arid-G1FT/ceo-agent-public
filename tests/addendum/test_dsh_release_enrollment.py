"""Use inert files and a fake attestation/Hello boundary. No host, paid call, or project is created."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import os
import subprocess
import sys

import pytest
from scripts import dsh_enroll_release as cli, dsh_release_material as mat, dsh_greenfield_profile as profile
from services.control_plane import owner_runtime, windows_consent

def h(b):
    return hashlib.sha256(b).hexdigest()


def git(root, *args):
    return subprocess.check_output(["git","-C",str(root),*args], text=True).strip()


@pytest.fixture
def case(tmp_path, monkeypatch):
    root=tmp_path/"repo";root.mkdir()
    def write(p,b):
        p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b);return p
    # Genuine Git object for catalog; hashes point only to this test's inert material.
    exe=write(tmp_path/"host"/"DeepSeek Harness.exe",b"fake-app")
    archive=write(exe.parent/"resources/app.asar",b"fake-archive")
    py=write(tmp_path/"python.exe",b"fake-python")
    home=tmp_path/"testHome";(home/".synthetic").mkdir(parents=True)
    monkeypatch.setattr(Path,"home",classmethod(lambda cls:home))
    monkeypatch.setattr(sys,"executable",str(py));monkeypatch.setattr(sys,"prefix",sys.base_prefix)
    ver=".".join(map(str,sys.version_info[:3]))
    entry={"version":"0.3.0-rc.5", "source":"https://download.deepseek.com/dsh-desk/bin/win-x64/stable/deepseek-harness-0.3.0-rc.5-win-x64.exe",
           "installer_sha512":"a"*128,"publisher_cert_sha256":"b"*64, "python_version":ver,"python_sha":h(py.read_bytes()),
           "python_source":f"https://www.python.org/ftp/python/{ver}/python-{ver}-amd64.exe","program_sha":h(exe.read_bytes()),
           "archive_sha":h(archive.read_bytes()),"home_name":".synthetic","key_env":"SYNTHETIC_KEY",
           "selected_model":{"id":"gpt-6.2-astra","name":"synthetic","input":["text"],"reasoningEfforts":{"max":"max"}},
           "effort":"max","sdk_output_tokens":1000}
    write(root/cli.CATALOG,json.dumps({"schema":1,"profiles":{"known":entry}}).encode())
    write(root/".gitignore",b"build/\ndist/\n")
    git(root,"init","-q");git(root,"add",".")
    git(root,"-c","user.name=Test","-c","user.email=test@users.noreply.github.com","commit","-qm","synthetic material")
    build=git(root,"rev-parse","HEAD")
    write(root/mat.PRESENTER,b"synthetic presenter")
    write(root/mat.WEB/"index.html",b'<script src="/assets/index-main.js"></script>')
    asset=write(root/mat.WEB/"assets/index-main.js",build.encode())
    material=write(tmp_path/"desktop-material.json",mat.encoded(mat.inventory(root,build)))
    expected=h(material.read_bytes())
    verified=[]
    def fake_attestation(p,sha):
        verified.append((p,sha))
        if sha!=build or h(p.read_bytes())!=expected:raise ValueError("not attested")
    monkeypatch.setattr(cli,"_attest",fake_attestation)
    @contextmanager
    def lock(p,s):
        assert p.is_file()
        if h(p.read_bytes())!=s:raise ValueError("wrong qualification pin")
        yield None
    monkeypatch.setattr(cli,"pinned_read",lock)
    monkeypatch.setattr(cli.local_kernel,"ROOT",root)
    monkeypatch.setattr(windows_consent,"BINARY",root/mat.PRESENTER)
    monkeypatch.setattr(profile,"_path",lambda key:tmp_path/"profiles"/key/"profile.dpapi")
    monkeypatch.setattr(owner_runtime,"_private_dir",lambda p:p.mkdir(parents=True))
    monkeypatch.setattr(owner_runtime,"_crypt",lambda b,**kw:b)
    prompts=[]
    monkeypatch.setattr(windows_consent,"request",lambda *a:prompts.append(a))
    def run(*,commit=False,host="known",sha=build):
        return cli._run(sha,material,host,exe,commit)
    return SimpleNamespace(**locals())


def test_canonical_material_and_real_git_catalog_enroll_only(case):
    c=case
    assert c.run()=={"status":"VERIFIED_INSTALLATION_MATERIAL_ONLY","authority":"NONE","project_created":False}
    assert not c.prompts and not (c.tmp_path/"profiles").exists()
    r=c.run(commit=True)
    assert r["authority"]=="NONE" and not r["project_created"] and len(c.prompts)==1
    assert profile.load(r["enrollment"],c.build)["program_sha"]==h(b"fake-app")
    assert len(list((c.tmp_path/"profiles").rglob("*.dpapi")))==1
    assert not list(c.tmp_path.rglob("*.db")) and not list(c.tmp_path.rglob("*.sqlite*"))
    c.asset.write_bytes(c.asset.read_bytes()+b"tampered")
    with pytest.raises(RuntimeError,match="material changed"):profile.load(r["enrollment"],c.build)


@pytest.mark.parametrize("fault",["extra","missing","ui","presenter","app","archive","python","manifest","build","host",
                                  "wrong_catalog","wrong_platform","signer","cancel","late_ui","dpapi"])
def test_reject_changes_without_enrollment_or_new_authority(case,monkeypatch,fault):
    c=case;host="known";sha=c.build
    if fault=="extra":(c.asset.parent/"extra.js").write_text("extra")
    if fault=="missing":c.asset.unlink()
    if fault=="ui":c.asset.write_bytes(c.asset.read_bytes()+b"changed")
    if fault=="presenter":(c.root/mat.PRESENTER).write_text("changed")
    if fault=="app":c.exe.write_text("changed")
    if fault=="archive":c.archive.write_text("changed")
    if fault=="python":c.py.write_text("changed")
    if fault=="manifest":c.material.write_bytes(c.material.read_bytes()+b"\n")
    if fault=="build":sha="0"*40
    if fault=="host":host="local-self-selected"
    if fault=="wrong_catalog":(c.root/cli.CATALOG).write_text('{"profiles":{}}')
    if fault=="wrong_platform":monkeypatch.setattr(sys,"prefix",sys.base_prefix+"_venv")
    if fault=="signer":monkeypatch.setattr(cli,"_attest",lambda *a:(_ for _ in ()).throw(ValueError("untrusted source")))
    if fault=="dpapi":monkeypatch.setattr(owner_runtime,"_crypt",lambda *a:(_ for _ in ()).throw(OSError("no protected storage")))
    if fault in {"cancel","late_ui"}:
        def decision(*a):
            c.prompts.append(a)
            if fault=="cancel":raise RuntimeError("cancelled")
            (c.asset.parent/"late.js").write_text("late")
        monkeypatch.setattr(windows_consent,"request",decision)
    with pytest.raises((ValueError,RuntimeError,OSError)):c.run(commit=True,host=host,sha=sha)
    assert len(c.prompts)==(1 if fault in {"cancel","late_ui","dpapi"} else 0)
    assert not list(c.tmp_path.rglob("*.dpapi")) and not list(c.tmp_path.rglob("*.pending"))


def test_verifier_requires_exact_official_hosted_build_and_no_caller_overrides(tmp_path,monkeypatch):
    # Real command construction; no actual GitHub signature service or Windows owner is invoked.
    bin=tmp_path/"gh.exe";binary=tmp_path/"material.json";sha="f"*40; seen=[]
    monkeypatch.setattr(cli,"_gh",lambda:bin)
    for k in ("GH_HOST","GH_TOKEN","GH_CONFIG_DIR","SSL_CERT_FILE","PATH","GITHUB_ENTERPRISE_TOKEN"):
        monkeypatch.setenv(k,"caller-value")
    def call(args,**kw):
        seen.append((args,kw));return SimpleNamespace(returncode=1)
    monkeypatch.setattr(subprocess,"run",call)
    with pytest.raises(ValueError,match="attestation"):cli._attest(binary,sha)
    args,opts=seen[0]
    assert args==[str(bin),"attestation","verify",str(binary),"--repo",cli.REPO,"--signer-workflow",cli.WORKFLOW,
                  "--signer-digest",sha,"--source-digest",sha,"--source-ref","refs/heads/main",
                  "--cert-oidc-issuer","https://token.actions.githubusercontent.com",
                           "--deny-self-hosted-runners","--predicate-type","https://slsa.dev/provenance/v1"]
    assert not any(v=="caller-value" for v in opts["env"].values()) and opts["stdin"]==subprocess.DEVNULL


def test_checked_in_catalog_never_contains_test_fixture_or_private_paths():
    rows=json.loads((mat.ROOT/cli.CATALOG).read_text())["profiles"]
    assert "known" not in rows


def test_build_workflow_mints_no_attestation_in_build_and_does_not_publish_release():
    wf=(mat.ROOT/".github/workflows/dsh-desktop-material.yml").read_text(encoding="utf8")
    build,sign=wf.split("\n  attest:\n")
    assert "on: workflow_dispatch" in build and "pull_request" not in wf
    assert "github.repository == 'Arid-G1FT/ceo-agent-public' && github.ref == 'refs/heads/main'" in build
    assert "id-token:" not in build and "attestations:" not in build and "persist-credentials: false" in build
    assert "VITE_KERNEL_BUILD: ${{ github.sha }}" in build and "url:" not in wf
    assert "needs: build" in sign and "attestations: write" in sign and "id-token: write" in sign
    assert all(k not in sign for k in ("run:", "checkout", "contents: write"))
    assert "artifact-ids: ${{ needs.build.outputs.artifact }}" in sign and "subject-path: packet/desktop-material.json" in sign
    import re
    actions=re.findall(r"\buses: ([^ ]+)",wf)
    assert len(actions)==5 and all(re.fullmatch(r"actions/[a-z-]+@[a-f0-9]{40}",a) for a in actions)
    # These exact upstream GitHub commit objects (not merely tags' raw ref IDs) and action.yml files were resolved.
    assert actions == ["actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
                       "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020",
                       "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                       "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093",
                       "actions/attest-build-provenance@977bb373ede98d70efdf65b84cb5f73e068dcc2a"]


def test_rejected_publication_leaves_no_partial_profile(case,monkeypatch):
    c=case
    def fail(*a):raise OSError("local publication unavailable")
    monkeypatch.setattr(os,"rename", fail)
    with pytest.raises(OSError,match="publication unavailable"):c.run(commit=True)
    assert len(c.prompts)==1 and not list((c.tmp_path/"profiles").iterdir())



def test_failed_acl_does_not_leave_an_orphan_profile_directory(case,monkeypatch):
    c=case
    def failure(path):
        path.mkdir()
        raise OSError("fixture ACL initialization incomplete")
    monkeypatch.setattr(owner_runtime,"_private_dir",failure)
    with pytest.raises(OSError,match="initialization incomplete"):c.run(commit=True)
    assert len(c.prompts)==1 and list((c.tmp_path/"profiles").iterdir())==[]


def test_existing_profile_never_removed_when_new_publication_conflicts(case,monkeypatch):
    c=case
    from uuid import UUID
    target=UUID("12121212-1212-4212-8212-121212121212")
    monkeypatch.setattr(profile,"uuid4",lambda:target)
    existing=c.tmp_path/"profiles"/str(target);existing.mkdir(parents=True)
    (existing/"old").write_bytes(b"leave unchanged")
    with pytest.raises(FileExistsError):c.run(commit=True)
    assert (existing/"old").read_bytes()==b"leave unchanged"
    assert list(existing.parent.iterdir())==[existing]
