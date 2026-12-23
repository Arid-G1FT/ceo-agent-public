"""Verify locally staged first-party material; enroll only a separately qualified external host."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from scripts import dsh_greenfield_profile as profile, dsh_release_material as release, local_kernel
from scripts.dsh_greenfield_source import pinned_read

REPO = "Arid-G1FT/ceo-agent-public"
WORKFLOW = REPO + "/.github/workflows/dsh-desktop-material.yml"
CATALOG = "deploy/dsh/qualified-windows-hosts.json"


def _gh():
    # Resolve the default machine GitHub CLI install from HKLM, not cwd, PATH or user-provided flags.
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion",
                        0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        path = Path(winreg.QueryValueEx(key, "ProgramFilesDir")[0]) / "GitHub CLI" / "gh.exe"
    release.file_ok(path)
    return path


def _attest(path, build):
    # No caller-provided attestation bundle, trust root, server, or signer. An older CLI must fail.
    env = {k: os.environ[k] for k in ("SystemRoot", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")
           if k in os.environ}
    env.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    gh = _gh()
    proc = subprocess.run([str(gh), "attestation", "verify", str(path), "--repo", REPO,
                           "--signer-workflow", WORKFLOW, "--signer-digest", build,
                           "--source-digest", build, "--source-ref", "refs/heads/main",
                           "--cert-oidc-issuer","https://token.actions.githubusercontent.com",
                           "--deny-self-hosted-runners", "--predicate-type", "https://slsa.dev/provenance/v1"],
                          env=env, cwd=str(gh.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=60, check=False)
    release.need(proc.returncode == 0, "official hosted release attestation was not verified")


def _catalog(root, build):
    # The trust mapping is a reviewed Git object of the exact attested source. Not startup JSON or an env override.
    data = subprocess.check_output(["git", "--no-replace-objects", "-C", str(root), "cat-file", "blob",
                                    build + ":" + CATALOG])
    j = json.loads(data)
    release.need(j.keys() == {"schema", "profiles"} and j["schema"] == 1 and type(j["profiles"]) is dict,
                 "invalid reviewed host catalog")
    return j["profiles"]


def _config(entry, program, presenter):
    # The current installer supports a qualified *direct* CPython only. A venv without a trusted recipe is not enrolled.
    release.need(sys.prefix == sys.base_prefix, "direct qualified Python required; no trusted venv recipe in this installer")
    release.need(set(entry) == {"version", "installer_sha512", "publisher_cert_sha256", "source",
                                "python_version", "python_source", "python_sha", "program_sha", "archive_sha",
                                "home_name", "key_env", "selected_model", "effort", "sdk_output_tokens"},
                 "incomplete reviewed provenance")
    version = entry["version"]
    release.need(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?", version)
                 and entry["source"] == "https://download.deepseek.com/dsh-desk/bin/win-x64/stable/deepseek-harness-"
                 + version + "-win-x64.exe" and re.fullmatch(r"[0-9a-f]{128}", entry["installer_sha512"])
                 and all(re.fullmatch(r"[0-9a-f]{64}", entry[k]) for k in (
                     "publisher_cert_sha256", "python_sha", "program_sha", "archive_sha")),
                 "unqualified host reference")
    py = ".".join(map(str, sys.version_info[:3]))
    release.need(sys.implementation.name == "cpython" and entry["python_version"] == py
                 and entry["python_source"] == f"https://www.python.org/ftp/python/{py}/python-{py}-amd64.exe"
                 and program.name == "DeepSeek Harness.exe" and re.fullmatch(r"\.[a-z0-9-]+", entry["home_name"]),
                 "unsupported interpreter or installation layout")
    return {k: entry[k] for k in ("python_sha", "program_sha", "archive_sha", "key_env", "selected_model",
                                 "effort", "sdk_output_tokens")} | {
        "program": str(program), "consent_sha": presenter, "credential_home": str(Path.home() / entry["home_name"])}


def run(*, build, material, host, program, commit=False):
    release.need(os.name == "nt", "official Windows desktop required")
    return _run(build, material, host, program, commit)


def _run(build, material, host, program, commit):
    root = local_kernel.ROOT
    release.need(type(commit) is bool and release.head(root) == build, "installation release mismatch")
    local_kernel.verify_release(root, build)
    release.file_ok(material)
    release.need(material.stat().st_size <= 256*1024, "unsupported release manifest size")
    with ExitStack() as stack:
        raw = material.read_bytes()
        stack.enter_context(pinned_read(material, hashlib.sha256(raw).hexdigest()))
        _attest(material, build)
        inventory = release.inventory(root, build)
        # Byte-exact canonical material: no extra asset, duplicate field/name, or mixed build.
        release.need(raw == release.encoded(inventory), "staged files do not match the attested release")
        hosts = _catalog(root, build)
        release.need(host in hosts, "no independent vendor/Python qualification for this host; cannot enroll")
        files = inventory["files"]
        cfg = _config(hosts[host], program, files[release.PRESENTER])
        # Never locks 'just computed' host hashes. Product pins derive only from attested Git's catalog.
        for p, sha in ([(root / k,v) for k,v in files.items()] + [
                (program, cfg["program_sha"]), (program.parent/"resources/app.asar",cfg["archive_sha"]),
                (Path(sys.executable).resolve(strict=True), cfg["python_sha"])]):
            stack.enter_context(pinned_read(p,sha))
        check_material = lambda: release.need(raw == release.encoded(release.inventory(root,build)),
                                               "staged material changed before owner enrollment")
        profile.verify_files(cfg, cfg["consent_sha"])
        if not commit:
            return {"status": "VERIFIED_INSTALLATION_MATERIAL_ONLY", "project_created": False, "authority": "NONE"}
        return {"enrollment": profile._enroll_verified(cfg, build=build, presenter_sha=cfg["consent_sha"],
                    material_sha=hashlib.sha256(raw).hexdigest(), check_material=check_material),
                "project_created": False, "authority": "NONE"}


def main():
    parser = argparse.ArgumentParser(description="Check exact first-party release and qualified host; no project or spend")
    parser.add_argument("--build", required=True)
    parser.add_argument("--material", required=True, type=Path)
    parser.add_argument("--host", required=True, help="ID in the reviewed release catalog, never caller-supplied pins")
    parser.add_argument("--program", required=True, type=Path)
    parser.add_argument("--enroll", action="store_true", help="ask the real local owner once; default is dry-run")
    args = parser.parse_args()
    print(json.dumps(run(build=args.build, material=args.material, host=args.host,
                         program=args.program, commit=args.enroll), ensure_ascii=True))


if __name__ == "__main__":
    main()
