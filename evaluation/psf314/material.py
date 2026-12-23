"""Bounded read-only WiX Burn + Windows Installer data reconstruction. No installation."""
from __future__ import annotations
import hashlib,json,os,re,stat,subprocess,zipfile
from pathlib import Path,PurePosixPath
from urllib.request import Request,HTTPRedirectHandler,build_opener
from urllib.parse import urlsplit

HERE=Path(__file__).resolve().parent
EXE="https://www.python.org/ftp/python/3.14.11/python-3.14.11-amd64.exe"
EXE_SIZE=33396784
EXE_SHA="6151191bc5710e215e92edd214056313415330105e563c8028b78054539dabae"
WIX_URL="https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip"
WIX_SHA="6ac824e1642d6f7277d0ed7ea09411a508f6116ba6fae0aa5f2c7daa2ff43d31"
COS_URL="https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-windows-amd64.exe"
COS_SHA="be12bfd0f59136ea1c044edbca976a15b448a931239c58e020edc90dd6721695"
PARTS=("core.msi","exe.msi","lib.msi")
KEYS=("python.exe","pythonw.exe","python3.dll","python314.dll","DLLs/_sqlite3.pyd","DLLs/sqlite3.dll",
      "DLLs/_ssl.pyd","Lib/encodings/__init__.py","Lib/os.py","Lib/site.py","Lib/venv/scripts/nt/venvlauncher.exe","Lib/venv/scripts/nt/venvwlauncher.exe")
def need(ok,why):
    if not ok: raise ValueError(why)
def digest(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def packed(v):
    return json.dumps(v,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
def component(n):
    need(type(n) is str and re.fullmatch(r"[A-Za-z0-9_+(),.@#$! ~=-]{1,220}",n) and
         n not in (".","..") and not n.endswith(("."," ")) and
         n.split(".",1)[0].lower() not in {"nul","prn","aux","con",*(f"com{i}" for i in range(10)),*(f"lpt{i}" for i in range(10))},"unsafe path component")
    return n
def plain(p,dir=False):
    st=p.lstat();need(not getattr(st,'st_file_attributes',0)&1024 and not p.is_symlink() and
        (stat.S_ISDIR(st.st_mode) if dir else stat.S_ISREG(st.st_mode) and st.st_nlink==1),"not original regular material")
def inventory(top):
    plain(top,True);result={};known=set();size=0;count=0
    def failed(e): raise e
    for current,dirs,names in os.walk(top,followlinks=False,onerror=failed):
        for n in dirs+names:
            count+=1;need(count<=18000,"too many material paths")
            p=Path(current)/component(n);k=p.relative_to(top).as_posix()
            need(k.casefold() not in known,"ambiguous material spelling");known.add(k.casefold());plain(p,n in dirs)
            if n in names:
                s=p.stat().st_size;size+=s;need(s<=260_000_000 and size<=950_000_000,"material volume exceeded")
                result[k]=(s,digest(p))
    return result
def fetch(url,size,sha,out,github=False):
    class Redirect(HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            dest=urlsplit(newurl)
            need(github and req.full_url==url and dest.scheme=='https' and dest.hostname=='release-assets.githubusercontent.com' and not dest.username and not dest.port,"unexpected redirect")
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    h=hashlib.sha256();n=0
    with build_opener(Redirect()).open(Request(url,headers={"User-Agent":"CEO-PSF-qualification/1"}),timeout=40) as r,out.open('xb') as f:
        while b:=r.read(1024*1024):
            n+=len(b);need(n<=size,"download exceeds length");h.update(b);f.write(b)
    need(n==size and (sha is None or h.hexdigest()==sha),"fixed input length/digest differs")
def command(args,*,cwd=None,timeout=90,output=False):
    r=subprocess.run(list(map(str,args)),cwd=cwd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE if output else subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,timeout=timeout,check=False)
    need(r.returncode==0,"external verification or smoke failed: "+Path(str(args[0])).name)
    if output:
        need(len(r.stdout)<=4_000_000,"oversized verifier output")
        return json.loads(r.stdout.decode("utf-8-sig"))
def unpack_wix(zip_path,out):
    out.mkdir(); seen=set();total=0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            n=info.filename.rstrip("/");parts=n.split("/")
            need(1<=len(parts)<=10 and all(component(x) for x in parts) and n.casefold() not in seen,"invalid tool archive")
            seen.add(n.casefold());total+=info.file_size
            need(len(seen)<=1500 and total<=250_000_000 and info.file_size<=50_000_000 and
                 (info.external_attr>>16)&0o170000 in (0,0o100000,0o040000),"unexpected tool volume/type")
            p=out.joinpath(*parts);p.parent.mkdir(parents=True,exist_ok=True)
            if info.is_dir():p.mkdir(exist_ok=True);continue
            with z.open(info) as src,p.open("xb") as dst:
                while b:=src.read(1024*1024):dst.write(b)
    return out/"dark.exe"
def keyed(rows,n):
    out={}
    for row in rows:
        need(type(row) is list and len(row)==n and all(type(v) is str for v in row) and row[0] not in out,"ambiguous MSI table")
        out[row[0]]=row[1:]
    return out
def paths(m):
    need(set(m)=={"dirs","components","files","media"} and m["media"] and all(
        len(row)==1 and re.fullmatch(r"#[\w.-]+",row[0]) for row in m["media"]),"embedded CAB only")
    dirs=keyed(m["dirs"],3);comps=keyed(m["components"],2);files=keyed(m["files"],4);out={};seen=set()
    need("InstallDirectory" in dirs and dirs["InstallDirectory"][0]=="TARGETDIR" and 0<len(files)<=10000,"unsupported feature layout")
    def resolve(k,visited):
        if k=="InstallDirectory": return ()
        need(k not in visited and len(visited)<32 and k in dirs and k!="TARGETDIR","unmapped MSI directory")
        parent,n=dirs[k];parts=resolve(parent,visited|{k});n=n.split(':',1)[0].split('|')[-1]
        return parts if n=="." else (*parts,component(n))
    for fid,(comp,name,size) in files.items():
        component(fid);need(comp in comps and re.fullmatch(r"[0-9]{1,9}",size),"invalid persisted MSI file")
        p="/".join((*resolve(comps[comp][0],set()),component(name.split('|')[-1])))
        need(p.casefold() not in seen,"duplicate MSI target");seen.add(p.casefold());out[fid]=(p,int(size))
    return out
def reconstruct(exe,dark,pwsh,work):
    work.mkdir();burn=work/"burn";burn.mkdir();runtime=work/"runtime";runtime.mkdir()
    command([dark,"-nologo","-x",burn,exe],cwd=work,timeout=150)
    # Bound and reject links before following any output paths.
    inventory(burn); selected={}
    for name in PARTS:
        matches=[p for p in burn.rglob('*') if p.is_file() and p.name.casefold()==name]
        need(len(matches)==1,"missing or ambiguous embedded feature");selected[name]=matches[0]
    expected={};seen=set()
    for name,msi in selected.items():
        mapping=paths(command([pwsh,"-NoProfile","-NonInteractive","-File",HERE/"msi-map.ps1",msi],output=True))
        export=work/(name+".data");export.mkdir()
        command([dark,"-nologo","-x",export,msi,"-o",work/(name+".wxs")],cwd=work,timeout=125)
        inventory(export);files=export/"File";raw=inventory(files)
        need(set(raw)==set(mapping),"MSI table and CAB members disagree")
        for fid,(rel,size) in mapping.items():
            need(rel.casefold() not in seen and raw[fid][0]==size,"conflicting source files")
            seen.add(rel.casefold());expected[rel]=raw[fid];dest=runtime.joinpath(*PurePosixPath(rel).parts)
            dest.parent.mkdir(exist_ok=True,parents=True)
            with (files/fid).open("rb") as src,dest.open("xb") as dst:
                while b:=src.read(2**20):dst.write(b)
    need(all(k in expected for k in KEYS) and inventory(runtime)==expected and len(expected)>=500,"incomplete runtime closure")
    return runtime,expected
