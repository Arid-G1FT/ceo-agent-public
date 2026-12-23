"""Recovery of an ordinary Store, using a synthetic native owner/OS proof. No authority is issued here."""
from contextlib import contextmanager,closing
import hashlib,json,os,sqlite3,subprocess,sys
from pathlib import Path
from uuid import uuid4
import pytest
from services.control_plane import dsh_cold_scope as core,dsh_cold_handoff as h
from services.control_plane.host_common import fingerprint
from services.control_plane.store import Store

@pytest.fixture
def published(tmp_path,monkeypatch):
    path=tmp_path/'kernel.sqlite';db=Store(path);pid=str(uuid4());instance=str(uuid4());build='b'*40
    plan=str(uuid4());held='booking:old';epoch='a'*64;source='orig';retired='b'*64
    db.insert('projects',dict(project_id=pid)); db.insert('planning_cases',dict(project_id=pid))
    db.insert('settings',dict(setting_id=held,phase='STARTED'));ans={'fixture':'proposal'}
    db.insert('planning_records',dict(record_id=plan,project_id=pid,kind="PROPOSE",actor="new-lead",answer=ans,stamp=fingerprint(ans)))
    reviewer=str(uuid4()); rv={"verdict":"ACCEPT"};native_ref="test-only-source"
    db.insert('planning_records',dict(record_id=reviewer,project_id=pid,kind="REVIEW_PLAN",actor="other-reviewer",
             answer=rv,stamp=fingerprint(rv),native_source=native_ref))
    db.event(pid,'COLD_INDEPENDENT_REVIEW_CLOSED',dict(review=reviewer,proposal=plan,native_receipt=native_ref,
        verdict="ACCEPT",implementation_approved=False),fingerprint([epoch,"review-closed",native_ref]))
    mark=dict(schema='DEDICATED_NORMAL_WRITER_V1',file=list(core.identity(path)),scope=epoch,project=pid,
        instance=instance,build=build,origin=source,held=held,plan=plan,plan_ref=fingerprint(ans),review=reviewer,review_ref=fingerprint(rv),result="AWAITING_APPROVAL",retirement=retired)
    mark['proof']=fingerprint([pid,epoch,plan,mark['plan_ref'],mark['result'],held,reviewer,mark['review_ref']])
    mark['event']=fingerprint(['cold-normal-handoff-v1',dict(mark)])
    # No production path constructs this fixture. Real authorization/evidence is a separate source gate.
    db.event(pid,'COLD_OWNER_APPROVED',dict(scope=epoch,method="WINDOWS_HELLO",original=source,normal_writer_build=build),epoch)
    db.event(pid,'COLD_PRIOR_OPERATOR_RETIRED',dict(scope=epoch,original=source,provider_cancelled="NOT_VERIFIED"),retired)
    db.event(pid,'COLD_NORMAL_WRITER_HANDOFF',mark,mark['event'])
    with closing(core.Original(path,pid)) as owner:
        with owner.begin() as q:owner.install(q,epoch)
    from scripts import local_kernel
    from services.control_plane import owner_return
    from types import SimpleNamespace
    monkeypatch.setattr(h,'os',SimpleNamespace(name="nt",getpid=os.getpid))
    monkeypatch.setattr(owner_return,'windows_interactive_file_owner',lambda p,interactive:True)
    monkeypatch.setattr(local_kernel,'verify_release',lambda r,b:True)
    monkeypatch.setattr(h,'_load',lambda fid:mark)
    flags={'held':False}
    @contextmanager
    def slot(p):
        core.check(not flags['held'],'fixture: another process is still active');flags['held']=True
        try:yield
        finally:flags['held']=False
    monkeypatch.setattr(h,'_own_process_slot',slot)
    return db,pid,path,instance,build,mark

def test_ordinary_fresh_writer_restarts_unknown_cost_stays_no_orders(published):
    db,pid,path,instance,build,proof=published
    # Previous unmodified writer and ordinary unbound caller still cannot write.
    with pytest.raises(sqlite3.OperationalError):db.event(pid,"LEGACY",{},str(uuid4()))
    for n in range(2):
        with h.normal_writer(path,instance,build,pid):
            ordinary=Store(path);ordinary.event(pid,"NORMAL_SUPERVISION",{'cycle':n},str(uuid4()))
            with pytest.raises(core.Ineligible):
                with h.normal_writer(path,instance,build,pid):pass
            with pytest.raises(sqlite3.IntegrityError):ordinary.insert('projects',dict(project_id=str(uuid4())))
    assert db.get('settings',proof['held'])['phase']=='STARTED' and not db.list('tasks')
    with pytest.raises(sqlite3.OperationalError):db.event(pid,"STALE",{},str(uuid4()))

@pytest.mark.parametrize("fault",["copy","release","instance","project","result","old_bill"])
def test_copied_or_unverified_fresh_writer_refused(published,monkeypatch,tmp_path,fault):
    db,pid,path,instance,build,value=published
    if fault=='copy':
        new=tmp_path/'same-bytes.sqlite';new.write_bytes(path.read_bytes());path=new
    elif fault=='release':build='c'*40
    elif fault=='instance':instance=str(uuid4())
    elif fault=='project':pid=str(uuid4())
    else:monkeypatch.setattr(h,'_load',lambda f:{**value,('result' if fault=='result' else 'held'):'foreign'})
    with pytest.raises(core.Ineligible):
        with h.normal_writer(path,instance,build,pid):pass

def test_unmodified_public_baseline_cannot_write_migrated_store(published):
    db,pid,path,*_=published
    src=os.environ.get('CEO_TEST_PUBLIC_BASELINE')
    if not src:pytest.skip('supply exact clean public checkout')
    assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=src,text=True).strip()=='9f7e5f35dfae59dae65980e8bdc0e1ee05e8df4a'
    assert not subprocess.check_output(['git','status','--porcelain','--untracked-files=no'],cwd=src,text=True).strip()
    cmd="from services.control_plane.store import Store; import sys,sqlite3; d=Store(sys.argv[1]);\ntry: d.event(sys.argv[2],'ORDINARY',{},'old')\nexcept sqlite3.OperationalError as e:\n assert 'no such function' in str(e);sys.exit(0)\nsys.exit(2)"
    env={**os.environ,'PYTHONPATH':str(src),'PYTHONDONTWRITEBYTECODE':'1'}
    r=subprocess.run([sys.executable,'-c',cmd,str(path),pid],cwd=src,env=env,capture_output=True,text=True,timeout=20)
    assert r.returncode==0,r.stderr
