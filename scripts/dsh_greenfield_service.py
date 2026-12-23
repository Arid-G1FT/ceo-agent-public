"""First-party fresh-instance child. No migration, imported credentials, generic callback or HTTP role registration."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import re
import sys
from threading import Thread, Event
from time import monotonic, sleep

if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve(strict=True).parents[1]))

from scripts import local_kernel,dsh_greenfield_paths as layout
from services.control_plane import owner_runtime
from services.control_plane.dsh_cold_scope import identity, check
from services.control_plane.host_common import fingerprint, reject_secret
from services.control_plane.store import Store

ROLES=("lead","manager","worker","reviewer")


def recipe(installation, brief, scope):
    from services.control_plane.planning.contracts import Brief
    from packages.contracts.schemas import now
    from services.control_plane.native_direct_meter import ROUTE
    check(isinstance(installation,dict) and set(installation)-{"python_venv"}=={
        "python_sha","program","program_sha","archive_sha","consent_sha","credential_home","key_env",
        "selected_model","effort","sdk_output_tokens"},"installed DSH profile keys required")
    check(all(isinstance(installation[k],str) and re.fullmatch("[0-9a-f]{64}",installation[k])
              for k in ("python_sha","program_sha","archive_sha","consent_sha")),"missing independently enrolled pins")
    check(isinstance(scope,str) and 0<len(scope.strip())<=2000
          and installation["selected_model"]["id"]==ROUTE[1] and installation["effort"]==ROUTE[2]
          and type(installation["sdk_output_tokens"]) is int and 16<=installation["sdk_output_tokens"]<=120000
          and re.fullmatch("[A-Z][A-Z0-9_]{2,95}",installation["key_env"]),"unsupported scope or provider settings")
    check(isinstance(brief,dict) and not set(brief).intersection({"lead","executors","reviewer","experts"}),"supply scope, not native identities")
    reject_secret([scope,brief])
    actors=[fingerprint(["planning role placeholder",role]) for role in ROLES]
    value=Brief.model_validate({**brief,"lead":actors[0],"executors":actors[1:3],"reviewer":actors[3]})
    check(value.search_until>now() and not value.staffing,"expired scope or incompatible role plan")
    return value.model_dump(mode="json")


def seat_inputs(root,cfg):
    from services.control_plane.dsh_sdk_profile import closed_profile
    from services.control_plane.dsh_sdk_pipe import WindowsMinimalProbe
    from scripts.dsh_greenfield_launch import HOST_ENV
    parent=root/"dsh-private-seats"
    check(not os.path.lexists(parent),"new private seats only")
    owner_runtime._private_dir(parent)
    result=[]
    for i,role in enumerate(ROLES):
        unit=parent/(str(i)+"-"+role)
        unit.mkdir()
        work,store,home=(unit/n for n in ("work","events","home"))
        for d in (work,store,home):d.mkdir()
        credential=Path(cfg["credential_home"])
        blob=closed_profile(model=cfg["selected_model"],key_env=cfg["key_env"],credential_home=credential,work=work,store=store).encode()
        overlay=unit/"closed.yml"
        with overlay.open("xb") as f:f.write(blob)
        install=WindowsMinimalProbe(Path(cfg["program"]),cfg["program_sha"],cfg["archive_sha"],overlay,
                                    hashlib.sha256(blob).hexdigest(),home)
        result.append(dict(install=install,directory=work,store=store,
                           env={k:os.environ[k] for k in HOST_ENV if k in os.environ},
                           credential_home=credential,selected_model=cfg["selected_model"],key_env=cfg["key_env"],
                           effort=cfg["effort"],sdk_output_tokens=cfg["sdk_output_tokens"]))
    return result


def check_new(store,pid,instance):
    from services.control_plane.local_workbench import INSTANCE
    # A fresh registration, not a pre-existing draft or another project's copied snapshot.
    with store.connect() as con:
        check(con.execute("SELECT count(*) FROM projects").fetchone()[0]==1 and
              not any(con.execute("SELECT 1 FROM "+table+" LIMIT 1").fetchone()
                      for table in ("tasks","attempts","host_capabilities","responsibility_nodes")) and
              not con.execute("SELECT 1 FROM sqlite_master WHERE name='ceo_verified_cold_epoch'").fetchone(),
              "dedicated new registration only")
    x=store.get("planning_cases",pid)
    check(store.get("settings",INSTANCE)["instance"]==instance and
          len(store.list("settings"))==1 and x["stage"]=="SCOPING" and not x["authorization"] and not x["revoked"]
          and not x["calls"] and not x["pending"] and not x["bindings"] and not x["engineering"]["scope"]
          and not x["engineering"]["revisions"] and not x["engineering"]["source"], "not an empty first registration")
    return x


def advance(team,server,alive):
    from services.control_plane import native_planning,workbench_external_funding
    from services.control_plane import planning
    db=Store()
    while not server.should_exit and alive():
        sleep(.75)
        if not alive() or server.should_exit:return
        state=db.get("planning_cases",team.pid)
        if state["revoked"] or state["pending"]:return
        if state["stage"] in {"SCOPING","AWAITING_APPROVAL"}: continue
        offer=workbench_external_funding.view(db,team,state) or {}
        if offer.get("status") in {"NEEDS_CONFIRMATION","CONFIRMING"}:continue
        if offer.get("status")!="APPROVED":return
        if state["stage"]!="ACTIVE" and not planning.view(db,team.pid).get("next"):return
        if not alive() or server.should_exit:return
        try:native_planning.command(team,{"op":"next"})
        except Exception:return  # no retry or substitution after an indeterminate attempt
        if db.get("planning_cases",team.pid)["version"]==state["version"]:return


def start():
    from scripts.dsh_greenfield_launch import receive,send
    from services.control_plane import dsh_private_runtime,dsh_native_team,local_workbench,windows_consent
    from services.control_plane.planning.engineering import revise
    from services.control_plane.owner_return import ExistingOwnerStore, configured_database
    request=receive(sys.stdin.buffer)
    cfg=request["installation"]; path=configured_database(); pid=request["project"]; inst=request["instance"]
    build=request["build"]; ports=request["ports"]; epoch=request["epoch"]; scope=request["scope"]
    layout.check_env(path,request["directories"])
    dist,path=local_kernel._validated(path,inst,build,pid)
    check(identity(path)==tuple(request["physical"]) and windows_consent.available(path,cfg["consent_sha"]),
          "wrong new database or enrolled owner")
    check_new(ExistingOwnerStore(path),pid,inst)
    with ExitStack() as stack:
        socks=local_kernel.bind_pair(stack,ports)
        for sock in socks:sock.listen(8)
        publication=stack.enter_context(owner_runtime.retained_publication())
        item=publication.item
        send(sys.stdout.buffer,{"runtime_key":item.instance,"epoch":epoch})
        check(receive(sys.stdin.buffer)=={"start":epoch},"no original parent launch confirmation")
        import json
        proof=json.loads(owner_runtime._crypt(owner_runtime._read_file(path.parent/"launch-observation.dpapi"),decrypt=True))
        check(proof["directories"]==layout.capture(path)==request["directories"] and
              proof["brief_ref"]==fingerprint([scope,request["brief"]]) and proof["profile_ref"]==fingerprint(cfg) and
              proof["authority"]=="NONE" and proof["kind"]=="FIRST_PARTY_START_NOT_OWNER_CONSENT" and
              (proof["runtime_key"],proof["pid"],proof["created"],proof["epoch"],proof["project"],proof["instance"],
               proof["build"],proof["db_file"],proof["ports"])==
              (item.instance,os.getpid(),item.started,epoch,pid,inst,build,list(identity(path)),ports),
              "no matching parent record for this first process")
        local_workbench.RUNNING_BUILD=build
        db=Store(path)
        state=check_new(db,pid,inst)
        revise(db,pid,state["version"],scope)
        runtime=dsh_private_runtime.open_project_runtime(pid,seat_inputs(path.parent,cfg))
        stack.callback(runtime.close)
        team=dsh_native_team.bind_unenrolled(db,pid=pid,instance=inst,build=build,bank=runtime.bank,
            ordered_sessions=runtime.sessions,role_by_seat=dict(zip(runtime.sessions,ROLES,strict=True)),
            brief_template=request["brief"])
        # No model or owner action in this launch. Existing Kernel routes decide all future work.
        gate=Event();disconnected=Event()
        class BoundGate:
            def wait(self,delay):
                return gate.wait(delay) and self.is_set()
            def is_set(self):
                if not gate.is_set():return False
                try:
                    layout.check_env(path,request["directories"])
                    if not publication.current():raise ValueError("original runtime unavailable")
                except (OSError,ValueError,RuntimeError):
                    gate.clear();disconnected.set();return False
                return True
        def ready():
            until=monotonic()+90
            while monotonic()<until:
                try:
                    for port in ports:local_kernel.probe(port,inst,build,pid)
                except Exception:sleep(.15);continue
                send(sys.stdout.buffer,{"ready":epoch})
                try:
                    if receive(sys.stdin.buffer)=={"opened":epoch}:
                        gate.set()
                        # Parent never sends further commands. EOF or unexpected input removes readiness.
                        sys.stdin.buffer.read(1)
                finally:
                    gate.clear();disconnected.set()
                return
            disconnected.set()
        Thread(target=ready,daemon=True).start()
        local_kernel._serve_validated(path,dist,build,inst,pid,ports,cfg["consent_sha"],None,None,socks,None,
                                     initial=team,initial_gate=BoundGate(),initial_closed=disconnected,initial_runtime=publication)


if __name__=="__main__":
    start()
