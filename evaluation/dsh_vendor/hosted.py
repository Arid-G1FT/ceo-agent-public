"""Explicit, single reviewed-branch run. The local values are guards; authority comes from GitHub's run record."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from . import qualify as q

REPO = "Arid-G1FT/ceo-agent-public"
OWNER = "Arid-G1FT"
REPO_ID = "1507214110"
OWNER_ID = "172525650"
PREFIX = "refs/heads/ops/dsh-qualify-v030rc5/"
WORKFLOW = ".github/workflows/dsh-vendor-probe.yml"
OUTPUT = "ceo-vendor-qualification.json"


def exact_sha(v):
    return type(v) is str and re.fullmatch("[0-9a-f]{40}", v) is not None


def context(env,event,source):
    sha=env.get("GITHUB_SHA");ref=PREFIX+str(sha)
    needed={"GITHUB_ACTIONS":"true","RUNNER_OS":"Windows","RUNNER_ENVIRONMENT":"github-hosted",
            "GITHUB_REPOSITORY":REPO,"GITHUB_REPOSITORY_ID":REPO_ID,"GITHUB_REPOSITORY_OWNER_ID":OWNER_ID,
            "GITHUB_ACTOR_ID":OWNER_ID,"GITHUB_ACTOR":OWNER,"GITHUB_TRIGGERING_ACTOR":OWNER,
            "GITHUB_REF":ref,"GITHUB_REF_TYPE":"branch","GITHUB_EVENT_NAME":"push","GITHUB_RUN_ATTEMPT":"1",
            "GITHUB_WORKFLOW_REF":f"{REPO}/{WORKFLOW}@{ref}","GITHUB_WORKFLOW_SHA":sha}
    q.require(exact_sha(sha) and all(env.get(k)==v for k,v in needed.items()) and
              type(env.get("GITHUB_RUN_ID")) is str and re.fullmatch("[1-9][0-9]{0,19}",env["GITHUB_RUN_ID"]),
              "ineligible hosted run")
    repo=event.get("repository",{});sender=event.get("sender",{})
    q.require(repo.get("id")==int(REPO_ID) and repo.get("full_name")==REPO and repo.get("fork") is False and
              repo.get("private") is False and repo.get("owner",{}).get("id")==int(OWNER_ID) and
              sender.get("id")==int(OWNER_ID) and sender.get("login")==OWNER and sender.get("type")=="User" and
              event.get("created") is True and event.get("forced") is False and event.get("deleted") is False and
              event.get("before")=="0"*40 and event.get("after")==sha and event.get("ref")==ref,
              "not the original owner-created exact-source branch")
    approved=env.get("CEO_REVIEWED_VENDOR_SOURCE")
    q.require(exact_sha(source) and source==approved,"reviewed probe checkout mismatch")
    return {"repo":REPO,"run_id":env["GITHUB_RUN_ID"],"run_attempt":1,"workflow_commit":sha,
            "probe_source_commit":source}


def cleaned(raw):
    # Publish *only* exact constants, enumerated statuses and properly sized public hashes.
    # Never serialize arbitrary process output, exception text, paths, payload, or the original object.
    ident=raw["issuer_evidence"];members=raw["members_sha256"]
    q.require(type(ident) is dict and type(members) is dict and set(members)==set(q.MEMBERS) and
              all(type(s) is str and re.fullmatch("[0-9a-f]{64}",s) for s in
                  [*members.values(),ident.get("signer_sha256"),ident.get("tsa_sha256"),raw.get("unpacker_sha256")]),
              "incomplete public hash evidence")
    facts={"status":"REVIEW_REQUIRED","new_grant":False,"version":q.VERSION,"source":q.SOURCE,"size":q.SIZE,
           "sha512":base64.b64decode(q.SHA512_B64,validate=True).hex(),"unpacker_source":q.SEVEN}
    fixed={"trust":"windows_authenticode","registered_org":"91330105MACPN4X08Y",
           "revocation":"signer_and_tsa_online_policy","timestamp":"signtool_all_tw"}
    q.require(raw.get("new_grant") is False and all(raw.get(k)==v for k,v in facts.items()) and
              all(ident.get(k)==v for k,v in fixed.items()),"invalid public evidence")
    return {**facts,"issuer_evidence":{**fixed,"signer_sha256":ident["signer_sha256"],"tsa_sha256":ident["tsa_sha256"]},
            "members_sha256":{k:members[k] for k in sorted(q.MEMBERS)},"unpacker_sha256":raw["unpacker_sha256"]}


BLOCKED={"status":"BLOCKED","new_grant":False,"reason":"qualification_not_verified"}


def encoded(origin,result):
    data=json.dumps({"origin":origin,"result":result},sort_keys=True).encode("ascii")
    q.require(0<len(data)<=4096,"unexpected report length")
    return data


def publish(out,data):
    # Publish only a fully closed non-replacing file on the same NTFS volume.
    # A competing/stale final path is never deleted/overwritten. No fallback copy.
    fd,name=tempfile.mkstemp(prefix=".ceo-report-",dir=out.parent)
    stage=Path(name)
    try:
        with os.fdopen(fd,"wb") as f:
            q.require(f.write(data)==len(data),"unfinished report")
            f.flush();os.fsync(f.fileno())
        os.link(stage,out)
    finally:
        stage.unlink()


def readback(out,origin,receipt):
    digest=receipt["digest"];status=receipt["status"]
    q.require(re.fullmatch("[0-9a-f]{64}",digest) and status in ("BLOCKED","REVIEW_REQUIRED") and
              receipt["run"]==origin["run_id"] and receipt["sha"]==origin["workflow_commit"],"wrong report receipt")
    q.require(out.name==OUTPUT and out.resolve(strict=True)==out,"ambiguous report path")
    with out.open("rb") as f:
        info=os.fstat(f.fileno())
        q.require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and 0<info.st_size<=4096,
                  "not an ordinary bounded report")
        data=f.read(4097)
    q.require(len(data)==info.st_size and hashlib.sha256(data).hexdigest()==digest,"unexpected report bytes")
    result=json.loads(data)["result"]
    expected=BLOCKED if status=="BLOCKED" else cleaned(result)
    q.require(data==encoded(origin,expected),"unexpected report schema or origin")


def perform(env,event,source,out,*,emit=None):
    origin=context(env,event,source)
    q.require(out.name==OUTPUT and out.parent.resolve(strict=True)==out.parent and not os.path.lexists(out),
              "ambiguous report destination")
    try:
        raw=q._inspect()
    except q.Stop:
        result=dict(BLOCKED)  # an explicit qualification refusal, not a broken writer or unfinished invocation
    else:
        result=cleaned(raw)
    data=encoded(origin,result)
    publish(out,data)
    receipt={"digest":hashlib.sha256(data).hexdigest(),"run":origin["run_id"],"sha":origin["workflow_commit"],
             "status":result["status"]}
    readback(out,origin,receipt)
    if emit is not None:
        emit(receipt)
    return 0 if result["status"]=="REVIEW_REQUIRED" else 1


def emit(env,receipt):
    # Only after validated publication. Fixed names, bounded values, no arbitrary path or exception text.
    with open(env["GITHUB_OUTPUT"],"a",encoding="utf-8",newline="\n") as f:
        f.write("".join(f"report_{k}={v}\n" for k,v in receipt.items()))


def main():
    q.require(os.name=="nt","hosted Windows required")
    checkout=Path(__file__).resolve().parents[2]
    source=subprocess.check_output(["git","--no-replace-objects","-C",str(checkout),"rev-parse","HEAD"],text=True).strip()
    q.require(not subprocess.check_output(["git","--no-optional-locks","-C",str(checkout),"status","--porcelain",
                                           "--untracked-files=normal"],text=True).strip(),"unclean probe checkout")
    event=json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    env=os.environ;out=Path(env["RUNNER_TEMP"])/OUTPUT
    if sys.argv[1:]==["--check-report"]:
        origin=context(env,event,source)
        receipt={k:env["CEO_REPORT_"+k.upper()] for k in ("digest","run","sha","status")}
        readback(out,origin,receipt);emit(env,receipt)
    else:
        q.require(not sys.argv[1:],"unexpected arguments")
        perform(env,event,source,out,emit=lambda receipt:emit(env,receipt))
    # Exit zero means a completed allowlisted report, not that upstream verification passed.
    # The final workflow step fails for a genuine BLOCKED result after preserving its short report.
    return 0


if __name__=="__main__":
    try: exit_code=main()
    except Exception: exit_code=1;print("Hosted authorization or evidence precondition unavailable.")
    raise SystemExit(exit_code)
