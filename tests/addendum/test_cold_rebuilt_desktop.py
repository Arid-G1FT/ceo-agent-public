"""Only portable source matching is exercised here. Win32 and process retirement are NOT claimed."""
import os
from pathlib import Path
from types import SimpleNamespace
import json
import pytest
from services.control_plane import dsh_cold_desktop as d, dsh_cold_scope as c

@pytest.mark.skipif(os.name=="nt",reason="not a non-Windows host")
def test_non_windows_cannot_stage_or_present():
    with pytest.raises(c.Ineligible):d.StableProcess(1,1)
    with pytest.raises(c.Ineligible):
        with d.presenter((1,2)):pass

@pytest.fixture
def observed(tmp_path,monkeypatch):
    import psutil,http.client
    paths=[tmp_path/name for name in ('isolated.sqlite','application','operator.py')]
    for path in paths:path.write_bytes(b'fixture')
    db,exe,src=paths
    p=d.Pins(db,exe,d.digest(exe),src,d.digest(src),tmp_path,11,12,(11121,18121),"p","instance","a"*40)
    x=d.Desktop.__new__(d.Desktop);x.pins=p;x.file=db.open('rb');x.file_id=c.identity(db);x.witness=None
    data=dict(build=p.build,service="ceo-agent-kernel",instance=p.instance,backend="sqlite")
    flags={'file':True,'active':True,'ports':p.ports}
    x.proc=SimpleNamespace(alive=lambda:flags['active'])
    fake=SimpleNamespace(cmdline=lambda:[str(exe),str(src)],exe=lambda:str(exe),cwd=lambda:str(tmp_path),
       net_connections=lambda kind:[SimpleNamespace(status="LISTEN",laddr=SimpleNamespace(ip="127.0.0.1",port=i)) for i in flags["ports"]],
       open_files=lambda:[])
    monkeypatch.setattr(psutil,'Process',lambda pid:fake)
    monkeypatch.setattr(d,'_resource_in_use',lambda path,pid,start:flags['file'])
    monkeypatch.setattr(http.client,'HTTPConnection',lambda *a,**k:SimpleNamespace(request=lambda *a:None,close=lambda:None,
       getresponse=lambda:SimpleNamespace(status=200,read=lambda n:json.dumps(data).encode())))
    try:yield x,flags,data
    finally:x.file.close()

def test_same_process_and_artifact_observation_is_not_exit_or_authority(observed):
    x,f,v=observed;first=x.observe();assert len(first)==64 and x.witness=="OS_NAMED_FILE"
    assert not hasattr(x,'approve') and not hasattr(x,'pay') and not hasattr(x,'terminate')
    assert x.observe()==first

@pytest.mark.parametrize("fault",["build","file","ports","active","script"])
def test_never_infer_native_observation_from_just_port_or_path(observed,fault):
    x,f,v=observed
    if fault=="build":v['build']='b'*40
    elif fault=="file":f['file']=False
    elif fault=="ports":f['ports']=(121,123)
    elif fault=="active":f['active']=False
    else:x.pins.script.write_bytes(b'another package')
    with pytest.raises(c.Ineligible):x.observe()


@pytest.fixture
def original_profile(observed, monkeypatch):
    """Synthetic OS, actual files; never grants a seat or touches any process."""
    from dataclasses import replace
    import psutil
    x, flags, data = observed
    p = x.pins
    script = p.cwd / ("operator-" + p.build[:7] + ".py")
    script.write_bytes(b"isolated historical test script")
    x.pins = replace(p, script=script, script_sha=d.digest(script))
    proc = psutil.Process(p.pid)
    args = [str(p.executable), "-B", "-u", "-X", "utf8", str(script), "--mode", "serve-existing"]
    proc.cmdline = lambda: list(args)
    return x, flags, proc, args


def test_expected_legacy_command_is_recognized_but_not_a_historical_launch_receipt(original_profile):
    x, f, _, _ = original_profile
    with pytest.raises(c.Ineligible, match="startup script provenance unavailable") as failure:
        x.observe()
    assert "database witness unavailable" not in str(failure.value)
    assert not hasattr(x, "attestation")
    x.witness = None
    f["file"] = False
    with pytest.raises(c.Ineligible, match="startup script provenance unavailable; database witness unavailable"):
        x.observe()


@pytest.mark.parametrize("fault", ["mode", "extra", "alias", "python-switch", "script", "child", "recycled", "short"])
def test_unrelated_launches_never_get_the_recognized_legacy_observation(original_profile, fault):
    x, f, proc, args = original_profile
    if fault == "mode": args[-1] = "initialize"
    elif fault == "extra": args.append("--status")
    elif fault == "alias": args[-2] = "-m"
    elif fault == "python-switch": args[1] = "-I"
    elif fault == "script": args[5] = str(x.pins.cwd/"operator.py")
    elif fault == "short": args[:] = [str(x.pins.executable), str(x.pins.script)]
    elif fault == "child": f["ports"] = ()
    elif fault == "recycled": f["active"] = False
    with pytest.raises(c.Ineligible) as err:
        x.observe()
    assert "startup script provenance unavailable" not in str(err.value)
    assert not hasattr(x, "attestation")


def test_observe_legacy_psutil_uses_only_original_pid_listeners(observed, monkeypatch):
    import psutil
    x, f, _ = observed
    proc = psutil.Process(x.pins.pid)
    old = proc.net_connections
    del proc.net_connections
    proc.connections = lambda *,kind: old(kind=kind)
    monkeypatch.setattr(psutil, "net_connections", lambda *a,**k: pytest.fail("system-wide collection is not needed"))
    assert len(x.observe()) == 64
    f["ports"] = (999,)
    with pytest.raises(c.Ineligible, match="different loopback listeners"): x.observe()


def test_listener_error_is_never_downgraded_to_a_different_api(observed):
    import psutil
    x, *_ = observed
    proc = psutil.Process(x.pins.pid)
    proc.connections = lambda **k: pytest.fail("must not fall back on denial")
    def deny(**_): raise psutil.AccessDenied(x.pins.pid)
    proc.net_connections = deny
    with pytest.raises(psutil.AccessDenied): x.observe()


def test_native_psutil_can_read_one_current_process_loopback_socket():
    import psutil, socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1",0))
        sock.listen(1)
        assert sock.getsockname() in d._listeners(psutil.Process())


def test_verified_db_receipt_is_not_loaded_script_provenance(original_profile, monkeypatch):
    from dataclasses import replace
    from services.control_plane import owner_runtime
    x, f, _, _ = original_profile
    x.pins = replace(x.pins, runtime_key="1"*32)
    f["file"] = False
    ds, ino = x.file_id
    p = x.pins
    owner = SimpleNamespace(pid=p.pid, started=p.creation, database=str(p.database), db_device=ds, db_file=ino)
    monkeypatch.setattr(owner_runtime, "load", lambda key: owner)
    with pytest.raises(c.Ineligible, match="startup script provenance unavailable") as err: x.observe()
    assert "database witness unavailable" not in str(err.value)
    assert x.witness is None
    owner.started += 1
    with pytest.raises(c.Ineligible, match="different OS owner runtime receipt"): x.observe()


def test_identical_bytes_from_a_second_file_cannot_replace_original(original_profile):
    from dataclasses import replace
    x, *_ = original_profile
    other = x.pins.cwd/"other.sqlite"
    other.write_bytes(x.pins.database.read_bytes())
    x.pins = replace(x.pins, database=other)
    with pytest.raises(c.Ineligible, match="original process or database no longer present"): x.observe()


def test_legacy_name_must_agree_with_exact_build_and_current_file(original_profile):
    from dataclasses import replace
    x, _, _, _ = original_profile
    original = x.pins
    x.pins = replace(original, build="b"*40)
    with pytest.raises(c.Ineligible, match="different isolated launch"): x.observe()
    x.pins = original
    x.pins.script.write_bytes(b"changed")
    with pytest.raises(c.Ineligible, match="different isolated launch"): x.observe()
