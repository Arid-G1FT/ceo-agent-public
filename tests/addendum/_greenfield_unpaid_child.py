"""Isolated integration fixture: real local service/HTTP/DH pipes, simulated Windows and unpaid SDK seats."""
import os
from pathlib import Path
from types import SimpleNamespace
import sys
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from scripts import dsh_greenfield_service as svc,local_kernel
from services.control_plane import dsh_native_team as sdk,dsh_private_runtime,windows_consent,owner_runtime
from services.control_plane import owner_return
from services.control_plane.owner_return import ExistingOwnerStore
from services.control_plane.store import Store
import psutil

def launch(pid,_):
    rows=[]
    for n in range(4):
        sid=str(uuid4()); pipe=SimpleNamespace(live=lambda:True,session_id=sid,_proc=SimpleNamespace(pid=5010+n))
        seat=sdk.ClosedDshSeat(pipe,provider="openai-direct",model="gpt-6.2-astra",effort="max",server_version="fixture")
        seat.private_paths=[Path(os.environ["CEO_AGENT_DB"]).parent/f"f-{n}-{j}" for j in range(3)]
        seat.install_pins=("1"*64,"2"*64,"3"*64)
        seat.sdk_output_tokens=512;seat.startup_receipt=str(5+n)*64
        rows.append(seat)
    bank=sdk.DshProjectClient(pid,rows,SimpleNamespace(is_running=lambda:True))
    def forbidden(*a,**k):raise RuntimeError("test must never send to a provider")
    bank._send=forbidden; bank.close=lambda:None
    return SimpleNamespace(bank=bank,sessions=list(bank._seats),close=lambda:None)

if __name__=="__main__":
    svc.seat_inputs=lambda *a:[None]*4
    root=Path(os.environ["CEO_GREENFIELD_TEST_DIST"])
    local_kernel.verify_release=lambda r,b:root
    windows_consent.available=lambda *a,**kw:True
    owner_runtime._crypt=lambda b,**kw:b
    owner_runtime._windows=lambda:True
    owner_runtime._root=lambda:Path(os.environ["CEO_GREENFIELD_TEST_REGISTRY"])
    owner_runtime._process_started=lambda pid:int(psutil.Process(pid).create_time()*1000000)
    owner_runtime._private_dir=lambda d:d.mkdir(parents=True,exist_ok=False)
    owner_return.windows_interactive_file_owner=lambda *a,**k:True
    dsh_private_runtime.open_project_runtime=launch
    # Real registration, publication, lifespan, refresh, unique discovery and cleanup;
    # only the platform-specific ACL, Win32 clock and DPAPI primitive are simulated.
    svc.start()
