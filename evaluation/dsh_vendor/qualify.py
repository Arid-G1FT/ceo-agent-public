"""Disposable hosted-Windows experiment; reduced public evidence only. Never registers an installation."""
import base64
import hashlib
import io
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import threading
from urllib.request import HTTPRedirectHandler, build_opener

SIZE = 312752944
SHA512_B64 = "4yCg1u5eZXULCDoK/B628OdpjNvcCWxz1aKSPz2rjsPCGxCPwSFj8DII0vpZb49oniVvpO3u+Embvk47gbeiXA=="
VERSION = "0.3.0-rc.5"
SOURCE = f"https://download.deepseek.com/dsh-desk/bin/win-x64/stable/deepseek-harness-{VERSION}-win-x64.exe"
SEVEN = "b88c6bc09339de32f7d18bbab900686b244f42ba"
NEST = "$PLUGINSDIR/app-64.7z"
MEMBERS = {"DeepSeek Harness.exe": 400*1024**2, "resources/app.asar": 512*1024**2}


class Stop(RuntimeError):
    """Report only fixed reasons; don't disclose arbitrary tool output or credential/runner paths."""


def require(ok, msg):
    if not ok: raise Stop(msg)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Stop("redirected distribution")


def fetch(path):
    with build_opener(NoRedirect).open(SOURCE,timeout=30) as src, path.open("xb") as dst:
        require(src.status==200 and src.geturl()==SOURCE, "not exact official package")
        copy_bounded(src,dst,SIZE)
    require(package_ok(path), "whole-file digest or size mismatch")


def copy_bounded(src,dst,limit):
    size=0
    while chunk:=src.read(512*1024):
        size+=len(chunk)
        require(size<=limit,"bounded byte length exceeded")
        dst.write(chunk)
    return size


def hashfile(path, name):
    with path.open("rb") as f: return hashlib.file_digest(f,name).hexdigest()


def package_ok(path):
    return path.stat().st_size==SIZE and hashfile(path,"sha512")==base64.b64decode(SHA512_B64,validate=True).hex()


def proc_bytes(args, target, limit, seconds, *, cwd):
    p=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,cwd=cwd)
    # No stream is accumulated without a small explicit bound, and a wedged unpacker is terminated.
    timer=threading.Timer(seconds,p.kill);timer.start()
    try:
        with p.stdout:
            count=copy_bounded(p.stdout,target,limit)
        require(p.wait(timeout=5)==0,"unpacker did not finish cleanly")
        return count
    finally:
        timer.cancel()
        if p.poll() is None:p.kill()
        p.wait()


def entry(listing, wanted, limit):
    # Only selected file bytes are streamed; no archive-provided path is used for filesystem writes.
    found=[]
    for section in listing.decode("utf-8","strict").strip().replace("\r\n","\n").split("\n\n"):
        fields={}
        for line in section.splitlines():
            if " = " not in line:continue
            k,v=line.split(" = ",1)
            require(k not in fields,"ambiguous archive record")
            fields[k]=v
        name=fields.get("Path","").replace("\\","/")
        if name.casefold()!=wanted.casefold():continue
        require(name==wanted and fields.get("Size","").isascii() and fields["Size"].isdecimal(),
                "ambiguous target name or size")
        attrs=fields.get("Attributes","").split()
        windows=attrs[0] if attrs and not attrs[0].startswith("-") else ""
        mode=fields.get("Mode","")
        require(fields.get("Folder","-")!="+" and "D" not in windows and "L" not in windows and
                not any(x.startswith(("l","d")) for x in attrs) and (not mode or mode.startswith("-")) and
                not any(k in fields for k in ("Symbolic Link","Hard Link","Reparse Point")) and
                fields.get("Anti","-")!="+" and fields.get("Encrypted","-")!="+" and
                fields.get("Alternate Stream","-")!="+","not a regular artifact member")
        n=int(fields["Size"])
        require(0<n<=limit,"member has invalid size")
        found.append(n)
    require(len(found)==1,"missing or duplicated expected file")
    return found[0]


def stream_member(tool, archive, wanted, cap, dest):
    listing=io.BytesIO()
    proc_bytes([tool,"l","-slt","-ba","-sccUTF-8","-bsp0","--",archive],listing,16*1024**2,90,cwd=tool.parent)
    n=entry(listing.getvalue(),wanted,cap)
    member=wanted.replace("/","\\") if os.name=="nt" else wanted
    with dest.open("xb") as f:
        actual=proc_bytes([tool,"x","-so","-spd","-y","-bsp0","--",archive,member],f,n,120,cwd=tool.parent)
    require(n==actual,"member length mismatch")


def one(tool, package, work):
    work.mkdir(exist_ok=False)
    inner=work/"payload.7z"
    stream_member(tool,package,NEST,SIZE,inner)
    result={}
    for i,(name,cap) in enumerate(MEMBERS.items()):
        # Fixed inert destinations, outside executable/DLL search paths.
        dest=work/(str(i)+".data")
        stream_member(tool,inner,name,cap,dest)
        result[name]=hashfile(dest,"sha256")
    return result


def capture(tool,package,work,win_evidence):
    require(package_ok(package),"untrusted package")
    # win_evidence calls the fixed first-party verifier now; result is never read from a supplied report file.
    identity=win_evidence(package)
    require(set(identity)=={"signer_sha256","tsa_sha256","trust","registered_org","revocation","timestamp"} and
            identity["trust"]=="windows_authenticode" and identity["registered_org"]=="91330105MACPN4X08Y"
            and identity["revocation"]=="signer_and_tsa_online_policy" and identity["timestamp"]=="signtool_all_tw"
            and all(isinstance(identity[k],str) and len(identity[k])==64 and
                    set(identity[k])<=set("0123456789abcdef") for k in ("signer_sha256","tsa_sha256")),"incomplete OS trust evidence")
    tool_hash=hashfile(tool,"sha256")
    first=one(tool,package,work/"round1");second=one(tool,package,work/"round2")
    require(first==second and set(first)==set(MEMBERS) and package_ok(package)
            and tool_hash==hashfile(tool,"sha256"),"repeat extraction or final source mismatch")
    return {"status":"REVIEW_REQUIRED","new_grant":False,"version":VERSION,"source":SOURCE,"size":SIZE,
            "sha512":base64.b64decode(SHA512_B64).hex(),"issuer_evidence":identity,
            "unpacker_source":SEVEN,"unpacker_sha256":tool_hash,"members_sha256":first}


def main():
    require(os.name=="nt" and os.getenv("GITHUB_ACTIONS")=="true" and
            os.getenv("GITHUB_REPOSITORY")=="Arid-G1FT/ceo-agent-public" and os.getenv("GITHUB_REF")=="refs/heads/main" and
            os.getenv("GITHUB_EVENT_NAME")=="workflow_dispatch" and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted",
            "requires a manually authorized temporary public-repo hosted Windows run")
    # These environment markers merely avoid accidental local execution; they are not an authority or attestation.
    print(json.dumps(_inspect(),sort_keys=True))


def _inspect():
    base=Path(os.environ["RUNNER_TEMP"])
    require(base.is_absolute() and base.resolve(strict=True)==base,"invalid disposable root")
    require(shutil.disk_usage(base).free>=5*1024**3,"insufficient disposable scratch")
    home=Path(__file__).resolve().parent
    shell=Path(os.environ["ProgramFiles"])/"PowerShell"/"7"/"pwsh.exe"
    require(shell.is_file(),"hosted PowerShell 7 unavailable")
    with tempfile.TemporaryDirectory(prefix="dsh-qualification-",dir=base) as tmp:
        work=Path(tmp)
        def ps(file,*args):
            p=subprocess.run([shell,"-NoProfile","-NonInteractive","-File",home/file,*args],stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=600,check=False,cwd=work)
            require(p.returncode==0,"native qualification stage blocked: "+file)
            return p.stdout.decode("utf-8-sig").strip()
        # The absolute tool path comes from a successful clean build at fixed upstream commit, not a CLI parameter.
        tool=Path(ps("build-unpacker.ps1",str(work/"source")))
        require(tool.is_absolute() and tool.resolve(strict=True)==tool and tool.is_relative_to(work/"source") and
                tool.is_file() and tool.name=="7zz.exe","unexpected unpacker build output")
        package=work/"untrusted-package.data";fetch(package)
        # Windows embedded Authenticode dispatch may be extension-sensitive. Keep the PE in the disposable directory,
        # with conventional .exe extension for trust inspection; never make it a command in this process.
        native=work/"distribution.exe";package.rename(native)
        proof=capture(tool,native,work,lambda p:json.loads(ps("trust-windows.ps1",str(p))))
        return proof


if __name__=="__main__":
    try: main()
    except Exception as exc:
        print(json.dumps({"status":"BLOCKED","new_grant":False,"reason":str(exc) if type(exc) is Stop else type(exc).__name__}))
        raise SystemExit(1)
