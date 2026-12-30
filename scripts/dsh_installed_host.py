"""Installed stock DSH archive evidence. No project, scope, seat or spending authority.

The OS verifies the vendor-signed executable. Its ElectronAsar resource binds
the archive header; the header binds entry content. This is independent of the
CEO release catalog and does not claim authenticity of external runtime code.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import unicodedata
import sys
import subprocess
from contextlib import ExitStack, contextmanager
from scripts.dsh_greenfield_source import pinned_read
from services.control_plane.dsh_cold_scope import check, identity

MAX_HEADER = 32 * 1024 * 1024
MAX_BLOCK = 16 * 1024 * 1024
MAX_ENTRIES = 100000
MAX_AUX_FILES = 10000
SDK = "dsh/node_modules/@deepseek-ai/"
VERSION = "0.2.2-rc.5"
VENDOR = "Hangzhou DeepSeek Artificial Intelligence Co., Ltd."
PACKAGES = ("dsh", "dsh-desktop-host", "dsh-sdk-minimal", "dsh-sdk-app", "dsh-sdk-jsonrpc-server")
REQUIRED = (SDK + "dsh-desktop-host/lib/cli.js",
            SDK + "dsh/lib/bin.js", SDK + "dsh-sdk-minimal/cordis.patch.yml")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, "duplicate vendor archive metadata")
        result[key] = value
    return result


def _json(data):
    return json.loads(data, object_pairs_hook=_pairs)


def _sha(value):
    return type(value) is str and bool(re.fullmatch(r"[a-f0-9]{64}", value))


def header_ref(resource):
    data = _json(resource)
    check(type(data) is list and len(data) == 1 and type(data[0]) is dict
          and set(data[0]) == {"file", "alg", "value"}
          and type(data[0]["file"]) is str and data[0]["file"].replace("\\", "/").lower() == "resources/app.asar"
          and type(data[0]["alg"]) is str and data[0]["alg"].lower() == "sha256" and _sha(data[0]["value"]),
          "unsupported or missing signed ElectronAsar resource")
    return data[0]["value"]


def _name(name):
    return (type(name) is str and name not in ("", ".", "..") and unicodedata.normalize("NFC",name)==name
            and not name.endswith((" ", "."))
            and not re.fullmatch(r"(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])",name.split(".",1)[0].rstrip(" ."))
            and not any(c in name for c in '\\/:<>|"*?\x00') and all(ord(c) >= 32 for c in name))


def _entries(tree, prefix="", count=None, depth=0, unpacked=False):
    if count is None:
        count = [0]
    check(depth <= 128 and type(tree) is dict, "invalid archive directory")
    seen = set()
    for name, node in tree.items():
        check(_name(name) and name.casefold() not in seen and type(node) is dict, "ambiguous vendor entry name")
        seen.add(name.casefold())
        count[0] += 1
        check(count[0] <= MAX_ENTRIES, "archive entry limit exceeded")
        rel = prefix + name
        check("link" not in node and ("unpacked" not in node or node["unpacked"] is True),"unsupported linked or invalid unpacked entry")
        if "files" in node:
            check(set(node) <= {"files","unpacked"},"ambiguous vendor directory variant")
            yield from _entries(node["files"], rel + "/", count, depth+1, unpacked or node.get("unpacked") is True)
        else:
            outside=unpacked or node.get("unpacked") is True
            required={"size","integrity"} | (set() if outside else {"offset"})
            check(required <= set(node) <= required|{"unpacked","executable"}
                  and ("executable" not in node or type(node["executable"]) is bool),"ambiguous vendor file variant")
            yield rel, {**node,"unpacked":True} if outside else node


def _digest_entry(src, node):
    size = node.get("size")
    integ = node.get("integrity")
    check(type(size) is int and size >= 0 and type(integ) is dict
          and set(integ) == {"algorithm", "hash", "blockSize", "blocks"}
          and integ["algorithm"] == "SHA256" and _sha(integ["hash"])
          and type(integ["blockSize"]) is int and 0 < integ["blockSize"] <= MAX_BLOCK
          and type(integ["blocks"]) is list and all(_sha(h) for h in integ["blocks"])
          and len(integ["blocks"]) == max(1,(size + integ["blockSize"] - 1)//integ["blockSize"]),
          "missing or unsupported vendor entry integrity")
    whole = hashlib.sha256()
    left = size
    for expected in integ["blocks"]:
        n = min(left, integ["blockSize"])
        chunk = src.read(n)
        check(len(chunk) == n and hashlib.sha256(chunk).hexdigest() == expected, "vendor entry block changed")
        whole.update(chunk)
        left -= n
    check(left == 0 and whole.hexdigest() == integ["hash"], "vendor entry content changed")


def verify_archive(archive, expected_header, *, retain=None, verified_archive=None):
    """Verify packed payloads against the OS-authenticated header.

    Signed header integrity is verified for packed and unpacked payloads;
    reject extra/missing/redirected unpacked entries and external links. This
    is package evidence, not whole-process or owner authorization.
    """
    check(_sha(expected_header), "verified signed archive reference required")
    identity(archive)
    with archive.open("rb") as src:
        raw = src.read(8)
        check(len(raw) == 8, "invalid ASAR header")
        one, length = struct.unpack("<II", raw)
        check(one == 4 and 8 <= length <= MAX_HEADER, "unsupported ASAR header size")
        pickle = src.read(length)
        check(len(pickle) == length, "truncated ASAR header")
        payload, n = struct.unpack_from("<II", pickle)
        padding=(-n)%4  # Electron Pickle.writeString uses DWORD alignment and zero fill.
        check(payload + 4 == length and n <= length-8 and length == 8+n+padding
              and pickle[8+n:] == b"\0"*padding, "noncanonical ASAR header pickle")
        text = pickle[8:8+n]
        check(hashlib.sha256(text).hexdigest() == expected_header, "vendor archive header changed")
        header = _json(text)
        check(type(header) is dict and set(header) == {"files"}, "unsupported archive header shape")
        entries = dict(_entries(header["files"]))
        base = 8 + length
        end = archive.stat().st_size
        unpacked = set()
        intervals=[]
        unpack_root = Path(str(archive)+".unpacked")
        for rel, node in entries.items():
            check("link" not in node,"unsupported linked native dependency")
            if node.get("unpacked"):
                check(node.get("unpacked") is True,"invalid unpacked entry")
                p=unpack_root.joinpath(*rel.split("/"));identity(p)
                check(type(node.get("size")) is int and p.stat().st_size==node["size"],"unpacked size changed")
                if retain is not None:retain(p,node.get("integrity",{}).get("hash"))
                with p.open("rb") as found:_digest_entry(found,node)
                unpacked.add(rel);continue
            size, off = node.get("size"), node.get("offset")
            check(type(size) is int and size >= 0 and type(off) is str and bool(re.fullmatch(r"[0-9]{1,18}", off))
                  and base + int(off) + size <= end, "invalid packed archive entry")
            if size:intervals.append((int(off),int(off)+size))
            if verified_archive is None:
                src.seek(base + int(off))
                _digest_entry(src, node)
        intervals.sort()
        check(all(intervals[i-1][1]<=intervals[i][0] for i in range(1,len(intervals))),"overlapping or aliased packed entries")
        _unpacked_inventory(unpack_root,unpacked)
        required = (*REQUIRED, *(SDK+p+"/package.json" for p in PACKAGES))
        check(all(name in entries and not entries[name].get("unpacked") for name in required), "missing supported native SDK entry")
        for package in PACKAGES:
            node = entries[SDK+package+"/package.json"]
            check(not node.get("unpacked") and "link" not in node and node["size"] <= 65536, "invalid SDK package manifest size")
            src.seek(base + int(node["offset"]))
            manifest = _json(src.read(node["size"]))
            check(manifest.get("name") == "@deepseek-ai/"+package and manifest.get("version") == VERSION,
                  "unsupported native SDK package release")
        return {"header_sha":expected_header, "entries":len(entries), "sdk_version":VERSION,
                "packed_content_verified":True, "unpacked_entries":len(unpacked), "links":0,
                "external_runtime_coverage":"NOT_EVALUATED",
                "authority":"NONE"},unpacked



def _unpacked_inventory(root,expected):
    actual=set()
    if root.exists():
        check(root.resolve(strict=True)==root and root.is_dir(),"redirected unpacked vendor root")
        for p in root.rglob("*"):
            check(p.resolve(strict=True)==p and not p.is_symlink(),"redirected unpacked vendor entry")
            if p.is_dir():continue
            identity(p);actual.add(p.relative_to(root).as_posix())
            check(len(actual)<=MAX_ENTRIES,"unpacked entry limit exceeded")
    check(actual==expected,"untracked or missing external vendor module")


def _adjacent_inventory(program):
    names=set()
    for path in program.parent.iterdir():
        suffix=path.suffix.lower()
        check(suffix!=".node","untracked adjacent native module")
        if suffix==".dll":
            identity(path);check(path.name.casefold() not in {n.casefold() for n in names},"ambiguous adjacent DLL")
            names.add(path.name)
    return names


def _legal_subject(signer,legal_name):
    # Certificate DN is decoded by the OS with newline delimiters, avoiding
    # parsing quoted comma-containing vendor names from a simple CN string.
    attrs={}
    for line in signer.get("legalSubject","").splitlines():
        key,sep,value=line.strip().partition("=")
        if sep:attrs.setdefault(key,[]).append(value.strip().strip('"'))
    check(attrs.get("O")==[legal_name] and len(attrs.get("CN",[]))==1,"unverified legal publisher subject")
    return attrs["CN"][0]

def _windows_signature(program):
    """OS signature trust only; no selected host code executes."""
    check(os.name == "nt", "Windows native host verifier unavailable")
    import ctypes as c
    from ctypes import wintypes as w
    k = c.WinDLL("kernel32", use_last_error=True)
    k.GetSystemDirectoryW.argtypes = (w.LPWSTR,w.UINT)
    k.GetSystemDirectoryW.restype = w.UINT
    buf = c.create_unicode_buffer(32768)
    n = k.GetSystemDirectoryW(buf,len(buf))
    check(0 < n < len(buf), "Windows system verifier unavailable")
    ps = Path(buf.value)/"WindowsPowerShell/v1.0/powershell.exe"
    check(ps.is_file() and ps.resolve(strict=True)==ps,"Windows system signature verifier unavailable")
    # A constant command; the original file path is data, never PowerShell source.
    command = "$ErrorActionPreference='Stop';$s=Microsoft.PowerShell.Security\\Get-AuthenticodeSignature -LiteralPath $env:CEO_SELECTED_DSH_EXE;[pscustomobject]@{status=$s.Status.ToString();kind=$s.SignatureType.ToString();name=$s.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false);subject=$s.SignerCertificate.Subject;legalSubject=$s.SignerCertificate.SubjectName.Decode([System.Security.Cryptography.X509Certificates.X500DistinguishedNameFlags]::UseNewLines);thumbprint=$s.SignerCertificate.Thumbprint}|ConvertTo-Json -Compress"
    env={key:os.environ[key] for key in ("SystemRoot","WINDIR","TEMP","TMP","USERPROFILE","LOCALAPPDATA") if key in os.environ}
    env["PSModulePath"] = str(ps.parent/"Modules")
    env["CEO_SELECTED_DSH_EXE"] = str(program)
    p=subprocess.run([str(ps),"-NoLogo","-NoProfile","-NonInteractive","-Command",command],env=env,cwd=str(ps.parent),
                     stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=60, check=False)
    check(p.returncode == 0 and len(p.stdout) <= 16384,"installed host OS signature unavailable")
    signer=_json(p.stdout.decode("utf-8-sig"))
    check(type(signer) is dict and set(signer)=={"status","kind","name","subject","legalSubject","thumbprint"}
          and signer["status"]=="Valid" and signer["kind"] in {"Authenticode","Catalog"}
          and type(signer["subject"]) is str
          and type(signer["name"]) is str
          and type(signer["thumbprint"]) is str and re.fullmatch(r"[A-Fa-f0-9]{40}",signer["thumbprint"]),
          "installed host OS signature is not valid")
    return signer


def _windows_vendor_resource(program):
    signer=_windows_signature(program)
    check(signer["kind"]=="Authenticode" and signer["name"]==VENDOR and _legal_subject(signer,VENDOR)==VENDOR,
          "installed host signer does not match selected vendor")
    import ctypes as c
    from ctypes import wintypes as w
    k = c.WinDLL("kernel32", use_last_error=True)
    # Load the PE as a data/image resource ONLY; no entrypoint, imports or
    # executable initialization is run.
    k.LoadLibraryExW.argtypes=(w.LPCWSTR,w.HANDLE,w.DWORD);k.LoadLibraryExW.restype=w.HMODULE
    k.FindResourceW.argtypes=(w.HMODULE,w.LPCWSTR,w.LPCWSTR);k.FindResourceW.restype=w.HRSRC
    k.SizeofResource.argtypes=(w.HMODULE,w.HRSRC);k.SizeofResource.restype=w.DWORD
    k.LoadResource.argtypes=(w.HMODULE,w.HRSRC);k.LoadResource.restype=w.HGLOBAL
    k.LockResource.argtypes=(w.HGLOBAL,);k.LockResource.restype=c.c_void_p
    k.FreeLibrary.argtypes=(w.HMODULE,);k.FreeLibrary.restype=w.BOOL
    h=k.LoadLibraryExW(str(program),None,0x2|0x20)
    check(h,"signed PE resource unavailable")
    try:
        r=k.FindResourceW(h,"ElectronAsar","Integrity")
        check(r,"signed ElectronAsar resource missing")
        size=k.SizeofResource(h,r)
        check(0<size<=65536,"invalid signed ElectronAsar resource")
        data=k.LoadResource(h,r)
        check(data,"signed resource data unavailable")
        ptr=k.LockResource(data)
        check(ptr,"signed resource bytes unavailable")
        return signer["thumbprint"].lower(),c.string_at(ptr,size)
    finally:k.FreeLibrary(h)


def _file_hash(path):
    identity(path)
    with path.open("rb") as src:return hashlib.file_digest(src,"sha256").hexdigest()



DATA_FILES = ("chrome_100_percent.pak","chrome_200_percent.pak","icudtl.dat",
              "resources.pak","snapshot_blob.bin","v8_context_snapshot.bin")
ALLOWED_DLL_SIGNERS = (VENDOR,"Microsoft Corporation","Microsoft Windows","Microsoft Windows Publisher")


@contextmanager
def installed_host_scope(program, expected=None):
    """Retain exact verified host inputs while owner enrollment or launch runs.

    Initial proof validates signed packed content once. An existing protected
    enrollment can reuse that proof only for identical pinned archive bytes.
    The unpacked signed files and explicitly selected local sidecars are
    rechecked at startup and retained, not rescanned per workorder.
    """
    check(isinstance(program,Path) and program.name=="DeepSeek Harness.exe","unsupported installed host path")
    identity(program)
    archive=program.parent/"resources/app.asar"
    exe_sha,asar_sha=_file_hash(program),_file_hash(archive)
    if expected is not None:
        check(type(expected) is dict and expected.get("schema")=="DSH_OWNER_SELECTED_ARTIFACTS_V1"
              and (exe_sha,asar_sha)==(expected.get("program_sha"),expected.get("archive_sha")),
              "different installed host bytes")
    with ExitStack() as stack:
        held=[]
        def retain(path,sha):
            check(_sha(sha),"invalid retained host digest")
            verify=stack.enter_context(pinned_read(path,sha));held.append(verify);return verify
        exe_check=retain(program,exe_sha);archive_check=retain(archive,asar_sha)
        signer,resource=_windows_vendor_resource(program)
        ref=header_ref(resource)
        if expected is not None:
            check((signer,ref)==(expected.get("signer"),expected.get("header_sha")),"different vendor host evidence")
        evidence,unpacked=verify_archive(archive,ref,retain=retain,verified_archive=asar_sha if expected is not None else None)
        # Only the installed Electron's adjacent code and named startup data;
        # unrelated extra runtime/installer trees are not enrolled or launched.
        adjacent={}
        for name in sorted(_adjacent_inventory(program)):
            path=program.parent/name
            sha=_file_hash(path);retained=retain(path,sha)
            code_sig=_windows_signature(path)
            check(code_sig["name"] in ALLOWED_DLL_SIGNERS and _legal_subject(code_sig,VENDOR if code_sig["name"]==VENDOR else "Microsoft Corporation")==code_sig["name"],"unverified adjacent native dependency signer")
            retained()
            adjacent[path.name]={"sha256":sha,"signer":code_sig["thumbprint"].lower()}
        check(adjacent,"missing installed Electron native dependencies")
        data={}
        for name in DATA_FILES:
            path=program.parent/name
            sha=_file_hash(path);retain(path,sha)()
            data[name]=sha
        result={**evidence,"schema":"DSH_OWNER_SELECTED_ARTIFACTS_V1","signer":signer,
                "program_sha":exe_sha,"archive_sha":asar_sha,
                "signed_adjacent_code":adjacent,"owner_selected_local_data":data,
                "external_runtime_coverage":"SIGNED_ARCHIVE_AND_ADJACENT_CODE_OWNER_PINNED_STARTUP_DATA",
                "authority":"NONE"}
        if expected is not None:check(result==expected,"changed or unsupported installed host artifact set")
        def verify_live():
            check(_adjacent_inventory(program)==set(adjacent),"late untracked adjacent code")
            _unpacked_inventory(Path(str(archive)+".unpacked"),unpacked)
            for verify in held:verify()
        verify_live()
        yield result,verify_live
        verify_live()


@contextmanager
def current_interpreter_scope(expected=None):
    """Verify the current Kernel interpreter, never a path supplied by a caller.

    Existing strict native Windows venv validation is reused when applicable.
    The OS validates the interpreter publisher; current exact Kernel release
    attestation/presenter still must be checked separately by enrollment.
    """
    from scripts.dsh_greenfield_source import venv_spec
    check(os.name=="nt" and sys.implementation.name=="cpython","trusted running Windows Kernel interpreter unavailable")
    exe=Path(sys.executable).resolve(strict=True)
    check(exe.name.lower()=="python.exe","unsupported running Kernel interpreter")
    with ExitStack() as stack:
        held=[]
        def keep_code(path):
            sha=_file_hash(path);held.append(stack.enter_context(pinned_read(path,sha)))
            signer=_windows_signature(path)
            check(signer["name"]=="Python Software Foundation" and _legal_subject(signer,"Python Software Foundation")==signer["name"],
                  "current Kernel interpreter publisher not verified")
            return {"path":str(path),"sha256":sha,"signer":signer["thumbprint"].lower()}
        result={"interpreter":keep_code(exe)}
        if Path(sys.prefix)!=Path(sys.base_prefix):
            base=Path(sys._base_executable).resolve(strict=True)
            cfg=Path(sys.prefix)/"pyvenv.cfg"
            observed=keep_code(base)
            cfg_sha=_file_hash(cfg);held.append(stack.enter_context(pinned_read(cfg,cfg_sha)))
            result["base"]=observed
            result["python_venv"]={"base":str(base),"base_sha":observed["sha256"],"config_sha":cfg_sha}
        def verify():
            venv_spec({"python_venv":result["python_venv"]} if "python_venv" in result else {})
            check(Path(sys.executable).resolve(strict=True)==exe,"different running Kernel interpreter")
            for f in held:f()
        verify()
        if expected is not None:check(result==expected,"different enrolled Kernel interpreter evidence")
        yield result,verify
        verify()
