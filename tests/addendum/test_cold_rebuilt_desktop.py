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
