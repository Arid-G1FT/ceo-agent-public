"""Installer-only greenfield DSH composition. No existing database, grant, network API or arbitrary child command."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import shutil
import sys
from threading import Thread
from uuid import uuid4

from scripts import local_kernel,dsh_greenfield_paths as layout
from scripts.dsh_greenfield_source import Birth, ENTRY, entry_sha, pinned_read, verify_child, venv_spec
from scripts.local_first_run import first_instance
from services.control_plane.dsh_cold_scope import identity, check
from services.control_plane import owner_runtime
from services.control_plane.host_common import fingerprint

MAX_FRAME = 128_000
HOST_ENV = ("SYSTEMROOT","WINDIR","SYSTEMDRIVE","LOCALAPPDATA","APPDATA","USERPROFILE",
            "HOMEDRIVE","HOMEPATH","TEMP","TMP","COMSPEC","PROGRAMFILES","PROGRAMFILES(X86)",
            "PROGRAMDATA","PROCESSOR_ARCHITECTURE","NUMBER_OF_PROCESSORS")


def send(stream, item):
    blob = json.dumps(item,allow_nan=False,separators=(",",":")).encode()
    check(len(blob) < MAX_FRAME, "oversized local launch request")
    stream.write(blob+b"\n"); stream.flush()


def receive(stream):
    line = stream.readline(MAX_FRAME)
    check(line.endswith(b"\n") and len(line)<MAX_FRAME, "incomplete local launch frame")
    return json.loads(line)


def _timed(stream, seconds=45):
    q = queue.Queue(maxsize=1)
    def read():
        try: q.put((True,receive(stream)))
        except Exception as exc: q.put((False,exc))
    Thread(target=read,daemon=True).start()
    try: ok, result = q.get(timeout=seconds)
    except queue.Empty: raise RuntimeError("local first-party startup timed out") from None
    if not ok: raise result
    return result


def launch_new(directory, *, goal, scope, brief, enrollment, build, ports, on_ready):
    """Called by the trusted installed Windows desktop, not HTTP, chat or a model tool.

    enrollment identifies an existing protected, release-bound native installation profile.
    This entry cannot create a profile, replace its pins or extend its permissions.
    Runs until the official child exits. A read-only on_ready notification does not approve work.
    """
    from services.control_plane import windows_consent
    from services.control_plane.planning.engineering import Intake
    from services.control_plane.host_common import reject_secret
    from scripts.dsh_greenfield_service import recipe
    check(os.name=="nt", "enrolled first-party Windows desktop required")
    check(isinstance(directory,Path) and not os.path.lexists(directory),
          "new destination only; no import, recovery or reuse")
    check(len(ports)==2 and len(set(ports))==2 and all(type(i) is int and 1024<=i<=65535 for i in ports),
          "two distinct explicit loopback ports required")
    from scripts.dsh_greenfield_profile import load
    with ExitStack() as stack:
        native_checks=[]
        installation=load(enrollment,build,retain=stack,native_checks=native_checks)
        spec=recipe(installation,brief,scope)
        Intake(key="first",goal=goal); reject_secret([goal,scope,brief])
        root=local_kernel.ROOT
        local_kernel.verify_release(root,build)
        entry=root/ENTRY; source=entry_sha(root,build); exe=Path(sys.executable).resolve(strict=True)
        check(windows_consent.pinned(installation['consent_sha']),"pinned owner presenter required")
        verified=[stack.enter_context(pinned_read(entry,source)),
                  stack.enter_context(pinned_read(exe,installation['python_sha']))]
        venv=venv_spec(installation)
        if venv is not None:
            for file,sha in ((venv.base,venv.base_sha),(venv.config,venv.config_sha)):
                verified.append(stack.enter_context(pinned_read(file,sha)))
        program=Path(installation["program"])
        for file,key in ((program,"program_sha"),(program.parent/"resources/app.asar","archive_sha"),
                        (windows_consent.BINARY,"consent_sha")):
            verified.append(stack.enter_context(pinned_read(file,installation[key])))
        for verify in native_checks:verify()
        record=first_instance(directory,goal)
        path=Path(record["database"])
        f=stack.enter_context(path.open("rb")); st=os.fstat(f.fileno()); physical=(st.st_dev,st.st_ino)
        check(physical==identity(path) and windows_consent.available(path,installation['consent_sha']),
              "genuine local owner route unavailable")
        directories=layout.make(path)
        birth=Birth(path,physical,record["project"],record["instance"],build,str(uuid4()),tuple(ports))
        argv=[str(exe),"-I","-B",str(entry)]
        env={k:os.environ[k] for k in HOST_ENV if k in os.environ}
        git=shutil.which("git")
        check(git and Path(git).is_absolute(),"trusted release reader unavailable")
        env["PATH"]=os.pathsep.join([str(Path(git).resolve().parent),str(exe.parent),
                                     str(Path(env["SYSTEMROOT"])/"System32")])
        env.update(CEO_AGENT_DB=str(path),CEO_AGENT_DB_BACKEND="sqlite",CEO_AGENT_PLANNING="1",
                   CEO_AGENT_LOCAL_DRAFTS="1",CEO_AGENT_OWNER_RETURN_RECEIPTS="1")
        env.update(layout.values(path))
        for verify in native_checks:verify()
        child=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=sys.stderr,
                               cwd=path.parent/"runtime-data"/"cwd",env=env,close_fds=True)
        released=False
        try:
            send(child.stdin,{"epoch":birth.epoch,"project":birth.project,"instance":birth.instance,"build":build,
                              "physical":list(physical),"directories":directories,"ports":list(ports),"installation":installation,
                              "brief":spec,"scope":scope})
            ack=_timed(child.stdout)
            observed=verify_child(child,birth,ack,argv,interpreter=exe,entry=entry,venv=venv)
            for verify in [*verified,*native_checks]: verify()
            check(identity(path)==physical and child.poll() is None,"original launch changed")
            # Persist *observations* under this fresh project only. Not read as an authority anywhere.
            out=directory/"launch-observation.dpapi"
            proof={**observed,"entry_sha":source,"interpreter_sha":installation["python_sha"],
                   "runtime_key":ack["runtime_key"],"directories":directories,"profile_ref":fingerprint(installation),
                   "brief_ref":fingerprint([scope,spec]),"kind":"FIRST_PARTY_START_NOT_OWNER_CONSENT"}
            sealed=owner_runtime._crypt(json.dumps(proof,sort_keys=True).encode())
            with out.open("xb") as dest: dest.write(sealed); dest.flush(); os.fsync(dest.fileno())
            send(child.stdin,{"start":birth.epoch})
            # Child emits readiness only after both paired interfaces answer for its project.
            final=_timed(child.stdout,seconds=120)
            check(final=={"ready":birth.epoch}, "no paired workbench readiness")
            verify_child(child,birth,ack,argv,interpreter=exe,entry=entry,venv=venv)
            local_kernel.verify_release(root,build)
            for verify in [*verified,*native_checks]:verify()
            for port in ports: local_kernel.probe(port,birth.instance,build,birth.project)
            check(identity(path)==birth.physical and layout.capture(path)==directories,"physical store changed before publication")
            send(child.stdin,{"opened":birth.epoch}); released=True
            on_ready({**observed,"url":f"http://127.0.0.1:{ports[0]}/decisions?project={birth.project}"})
            return child.wait()
        finally:
            child.stdin.close();child.stdout.close()
            if not released and child.poll() is None:
                child.terminate();child.wait(timeout=10)  # only our pre-admission child; no paid operation exists
