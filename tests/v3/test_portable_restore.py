import hashlib
import json
from pathlib import Path
import sqlite3
import zipfile
import pytest

from services.control_plane.store import Store
from tests.test_wp06_wp09_domains import client, project, plan, reviewed_attempt


def populated(client, tmp_path, monkeypatch):
    ledger=tmp_path/'ledger.json'
    ledger.write_text(json.dumps({'real_requests':47,'total_tokens':53528,'reserved_tokens':0}))
    monkeypatch.setenv('CEO_AGENT_LEDGER',str(ledger))
    p=project(client,'portable restore')
    task=plan(client,p['project_id'])['tasks'][0]
    reviewed_attempt(client,task['task_id'])
    backup=client.post('/api/v1/system/backups',json={})
    assert backup.status_code==201,backup.text
    return backup.json(),ledger


def test_restore_materializes_artifact_and_ledger_into_new_root(client,tmp_path,monkeypatch):
    backup,ledger=populated(client,tmp_path,monkeypatch)
    original=Store().list('artifacts')[0]
    original_bytes=Path(original['storage_path']).read_bytes()
    result=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert result.status_code==200,result.text
    restored=Store(result.json()['database_path'])
    artifact=restored.get('artifacts',original['artifact_id'])
    assert artifact['storage_path']!=original['storage_path']
    assert Path(artifact['storage_path']).read_bytes()==original_bytes
    assert Path(result.json()['ledger_path']).read_bytes()==ledger.read_bytes()
    assert result.json()['reference_integrity_verified'] is True
    assert Store().get('artifacts',original['artifact_id'])==original
    assert restored.get('settings','execution')['enabled'] is False


def test_package_hash_is_verified_before_open(client,tmp_path,monkeypatch):
    backup,_=populated(client,tmp_path,monkeypatch)
    with open(backup['storage_path'],'ab') as out:out.write(b'tampered')
    result=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert result.status_code==409


def test_snapshot_artifact_digest_must_match_registry(client,tmp_path,monkeypatch):
    populated(client,tmp_path,monkeypatch)
    artifact=Store().list('artifacts')[0]
    Path(artifact['storage_path']).write_bytes(b'changed')
    result=client.post('/api/v1/system/backups',json={})
    assert result.status_code==409


def test_duplicate_zip_entry_rejected_even_with_reconciled_container_hash(client,tmp_path,monkeypatch):
    backup,_=populated(client,tmp_path,monkeypatch)
    with zipfile.ZipFile(backup['storage_path'],'a') as out:
        out.writestr('manifest.json',out.read('manifest.json'))
    Store().update('backups',backup['backup_id'],{'sha256':hashlib.sha256(Path(backup['storage_path']).read_bytes()).hexdigest()})
    result=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert result.status_code==422


def rewrite_package(backup, change):
    path=Path(backup['storage_path'])
    with zipfile.ZipFile(path) as package:
        contents={name:package.read(name) for name in package.namelist()}
    manifest=json.loads(contents['manifest.json'])
    change(contents,manifest)
    manifest['files']={name:hashlib.sha256(data).hexdigest() for name,data in contents.items() if name!='manifest.json'}
    contents['manifest.json']=json.dumps(manifest).encode()
    with zipfile.ZipFile(path,'w') as package:
        for name,data in contents.items():package.writestr(name,data)
    Store().update('backups',backup['backup_id'],{'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})


@pytest.mark.parametrize('change', ['schema','escape','missing_artifact','dangling_evidence','missing_table','malformed_manifest','duplicate_artifact'])
def test_restore_rejects_invalid_structure(client,tmp_path,monkeypatch,change):
    backup,_=populated(client,tmp_path,monkeypatch)
    def alter(contents,manifest):
        if change=='schema':manifest['schema_version']='future/v100'
        elif change=='escape':contents['../escaped.txt']=b'escape'
        elif change=='missing_artifact':contents.pop(next(name for name in contents if name.startswith('artifacts/')))
        elif change=='malformed_manifest':manifest['artifacts']=None
        elif change=='duplicate_artifact':manifest['artifacts'].append(manifest['artifacts'][0])
        else:
            path=tmp_path/'tampered.sqlite3'
            path.write_bytes(contents['database.sqlite3'])
            with sqlite3.connect(path) as db:
                if change=='dangling_evidence':db.execute("UPDATE evidence SET data=json_set(data,'$.artifact_id','missing')")
                else:db.execute('DROP TABLE coordinator_messages')
            contents['database.sqlite3']=path.read_bytes()
    rewrite_package(backup,alter)
    response=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert response.status_code in (409,422),response.text
    assert Store().get('backups',backup['backup_id'])['status']=='CREATED'


def test_restore_reads_files_without_original_root_and_preserves_missing_budget(client,tmp_path,monkeypatch):
    backup,ledger=populated(client,tmp_path,monkeypatch)
    original=Store().list('artifacts')[0]
    Path(original['storage_path']).rename(Path(original['storage_path']).with_suffix('.unavailable'))
    response=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert response.status_code==200,response.text
    restored=Store(response.json()['database_path']).get('artifacts',original['artifact_id'])
    assert hashlib.sha256(Path(restored['storage_path']).read_bytes()).hexdigest()==original['sha256']
    def missing(contents,manifest):
        contents.pop('budget-ledger.json')
        manifest['budget']['status']='MISSING'
    rewrite_package(backup,missing)
    response=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert response.status_code==200,response.text
    assert response.json()['budget_restore']=='BLOCKED_MISSING_LEDGER'
    assert response.json()['ledger_path'] is None
    assert response.json()['execution_enabled'] is False
    assert json.loads(ledger.read_bytes())['total_tokens']==53528


def test_restored_copy_cannot_send_pending_notifications(client,tmp_path,monkeypatch):
    from tests.test_wp06_wp09_domains import routine_schedule
    from services.control_plane import routines
    _,_,schedule=routine_schedule(client)
    routines.execute_schedule(schedule['schedule_id'],'2026-11-18T00:17:00Z')
    backup=client.post('/api/v1/system/backups',json={}).json()
    result=client.post('/api/v1/system/backups/'+backup['backup_id']+'/restore-drill',json={})
    assert result.status_code==200,result.text
    monkeypatch.setenv('CEO_AGENT_DB',result.json()['database_path'])
    calls=[]
    monkeypatch.setattr(routines.ntfy,'publish',lambda *args:calls.append(args) or {'status':'sent'})
    routines.process_notifications('2026-11-18T00:18:00Z')
    assert calls==[]


def test_restore_preserves_version_and_v2_host_records(client,tmp_path,monkeypatch):
    from tests.v2_kernel.test_host import setup_work, result, capability, identity
    backup,ledger=populated(client,tmp_path,monkeypatch)
    original=Store().list('artifacts')[0]
    version=client.post(f"/api/v1/artifacts/{original['artifact_id']}/versions",json={
        'attempt_id':original['attempt_id'],'content':'version two'}).json()
    p,task,order=setup_work(client)
    saved=client.post('/api/v2/host/results',json=result(order)).json()
    capability(client,'reviewer')
    checked=client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review",json={
        'identity':identity('reviewer'),'evidence_refs':saved['evidence_ids'],'conclusion':'PASSED',
        'trace_id':'restore-review','idempotency_key':'restore-review'}).json()
    backup=client.post('/api/v1/system/backups',json={})
    assert backup.status_code==201,backup.text
    response=client.post('/api/v1/system/backups/'+backup.json()['backup_id']+'/restore-drill',json={})
    assert response.status_code==200,response.text
    restored=Store(response.json()['database_path'])
    assert restored.get('artifacts',version['artifact_id'])['version']=='2'
    assert restored.get('attempts',order['attempt_id'])['status']=='SUBMITTED'
    assert restored.get('reviews',checked['review_id'])['reviewer_type']=='HOST_INDEPENDENT'
    assert restored.get('host_work_orders',order['attempt_id'])['order']==order


def test_mobile_access_is_disabled_in_exports_and_restored_older_snapshots(client, tmp_path):
    mobile = {
        'mobile-invite/example': {'consumed': False},
        'mobile-device/example': {'revoked': False, 'secret_hash': 'synthetic-verifier'},
        'mobile-read/example/version': {'receipt': {'receipt_id': 'kept'}},
    }
    for key, fields in mobile.items():
        Store().insert('settings', {'setting_id': key, **fields})
    backup = client.post('/api/v1/system/backups', json={}).json()
    snapshot = tmp_path / 'portable.sqlite3'
    with zipfile.ZipFile(backup['storage_path']) as archive:
        snapshot.write_bytes(archive.read('database.sqlite3'))

    def check_portable(path):
        with sqlite3.connect(path) as database:
            rows = dict(database.execute("SELECT id, data FROM settings WHERE id LIKE 'mobile-%'"))
        assert 'mobile-invite/example' not in rows
        device = json.loads(rows['mobile-device/example'])
        assert device['revoked'] and not device.get('secret_hash')
        assert json.loads(rows['mobile-read/example/version'])['receipt'] == {'receipt_id': 'kept'}

    check_portable(snapshot)
    # Restore a readable pre-change snapshot with outstanding pairing records.
    def older(contents, manifest):
        with sqlite3.connect(snapshot) as db:
            for key, fields in mobile.items():
                db.execute('INSERT OR REPLACE INTO settings (id,data) VALUES (?,?)',
                           (key, json.dumps({'setting_id': key, **fields})))
        contents['database.sqlite3'] = snapshot.read_bytes()
    rewrite_package(backup, older)
    result = client.post('/api/v1/system/backups/' + backup['backup_id'] + '/restore-drill', json={})
    assert result.status_code == 200, result.text
    check_portable(result.json()['database_path'])
    assert not Store().get('settings', 'mobile-device/example')['revoked']
    assert not Store().get('settings', 'mobile-invite/example')['consumed']
