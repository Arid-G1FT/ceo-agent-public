"""Small final-only receipt. Nothing is published on a refusal, crash, or stale attempt."""
import hashlib,json,os,re
from pathlib import Path
from .material import EXE_SHA,KEYS,digest,need,packed,plain
def sealed(obj,run,head,source):
    fixed={"format":1,"status":"REVIEW_REQUIRED","version":"3.14.11","scope":"HOSTED_EXTRACTED_DIRECT_ONLY",
           "run":run,"head":head,"source":source,"exe_sha256":EXE_SHA,"identity":"hugo@python.org",
           "issuer":"https://github.com/login/oauth","authority":"NONE","consent":False,"paid":False,
           "extract_passes":2,"paired_listeners":2,"test_passed":2,"root":"5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"}
    hashes={"runtime_sha256","wheels_lock_sha256","wheel_layer_sha256","signer","tsa","root","tsa_root","sigstore_sha256"}
    need(type(obj) is dict and set(obj)==set(fixed)|hashes|{"keys","utc","files","wheels","native_modules"},"unrecognized receipt fields")
    for k,v in fixed.items():need(type(obj[k]) is type(v) and obj[k]==v,"not this run/profile")
    h=lambda s:type(s) is str and re.fullmatch("[0-9a-f]{64}",s)
    need(all(h(obj[k]) for k in hashes) and type(obj["keys"]) is dict and set(obj["keys"])==set(KEYS)
         and all(h(v) for v in obj["keys"].values()),"invalid evidence digest")
    need(type(obj["files"]) is int and 500<=obj["files"]<=10000 and obj["wheels"]==25 and type(obj["wheels"]) is int
         and type(obj["native_modules"]) is int and 5<=obj["native_modules"]<=1600,"invalid evidence count")
    need(re.fullmatch(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ",obj["utc"]) and len(packed(obj))<=4096,"invalid receipt time/size")
def atomic(path,data):
    tmp=path.with_name(path.name+".staging")
    # A fixed, exclusively created staging name and no-overwrite publication in the disposable runner temp.
    with tmp.open("xb") as f:f.write(data);f.flush();os.fsync(f.fileno())
    try:os.link(tmp,path)
    finally:tmp.unlink()
def read(path,run,head,source,expected):
    plain(path);need(path.stat().st_size<=4096 and re.fullmatch("[0-9a-f]{64}",expected),"invalid seal")
    b=path.read_bytes();need(hashlib.sha256(b).hexdigest()==expected,"seal mismatch")
    o=json.loads(b);sealed(o,run,head,source);need(packed(o)==b,"noncanonical receipt");return o
