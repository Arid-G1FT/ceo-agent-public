"""V3 scope: real deterministic scheduler policies; no external delivery."""
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import os
from pathlib import Path

import pytest

from services.control_plane import routines as r
from services.control_plane.store import Store
from services.coordinator import api as coordinator_api
from tests.test_wp06_wp09_domains import client, routine_schedule


@pytest.fixture
def offline_routine_client(monkeypatch, request):
    monkeypatch.setenv('CEO_AGENT_DB_BACKEND', 'sqlite')
    monkeypatch.delenv('CEO_AGENT_DB_EXISTING_ONLY', raising=False)
    monkeypatch.delenv('CEO_AGENT_OWNER_RETURN_RECEIPTS', raising=False)
    monkeypatch.delenv('CEO_AGENT_AUTH_REQUIRED', raising=False)
    monkeypatch.setattr(r, 'run_due_schedules', lambda: [])
    monkeypatch.setattr(coordinator_api, 'run_due_triggers', lambda: [])
    return request.getfixturevalue('client')


@pytest.mark.parametrize('cron,start,expected', [
    ('0 8 * * 0', '2026-11-14T00:00:00+00:00', '2026-11-15T08:00:00+00:00'),
    ('0 8 * * 7', '2026-11-14T00:00:00+00:00', '2026-11-15T08:00:00+00:00'),
    ('0 8 1 * 1', '2026-11-02T09:00:00+00:00', '2026-11-09T08:00:00+00:00'),
    ('5/10 * * * *', '2026-11-18T00:06:00+00:00', '2026-11-18T00:15:00+00:00'),
    ('0 0 29 2 *', '2025-03-01T00:00:00+00:00', '2028-02-29T00:00:00+00:00'),
    ('0 8 * * *', '2026-11-17T23:59:59+00:00', '2026-11-18T08:00:00+00:00'),
])
def test_standard_cron(cron, start, expected):
    assert r.next_cron(cron, datetime.fromisoformat(start), 'UTC').isoformat() == expected


@pytest.mark.parametrize('policy,expected', [
    ('skip', []), ('run_once', ['2026-11-18T08:17:00+00:00']),
    ('replay_all', ['2026-11-16T08:17:00+00:00', '2026-11-17T08:17:00+00:00']),
])
def test_catch_up_policy_is_consumed_once(client, monkeypatch, policy, expected):
    _, _, schedule = routine_schedule(client)
    db = Store()
    db.update('schedules', schedule['schedule_id'], {
        'timezone': 'UTC', 'next_run_at': '2026-11-16T08:17:00+00:00',
        'catch_up_policy': policy, 'max_catch_up_runs': 2,
    })
    monkeypatch.setattr(r, 'now', lambda: datetime(2026, 11, 18, 9, tzinfo=timezone.utc))
    r.run_due_schedules()
    assert [x['scheduled_at'] for x in db.list('schedule_runs')] == expected
    assert db.get('schedules', schedule['schedule_id'])['next_run_at'] == '2026-11-19T08:17:00+00:00'
    assert r.run_due_schedules() == []
    assert len(db.list('schedule_runs')) == len(expected)
    events = db.audit(schedule['project_id'])['events']
    assert any(e['event_type'] == 'SCHEDULE_CATCH_UP' and e['payload']['discarded'] == 3-len(expected) for e in events)


def test_schedule_utc_alias_cannot_generate_duplicate_report(client):
    _, _, schedule = routine_schedule(client)
    one = r.execute_schedule(schedule['schedule_id'], '2026-11-18T08:17:00+08:00')
    two = r.execute_schedule(schedule['schedule_id'], '2026-11-18T00:17:00Z')
    assert one['run_id'] == two['run_id']
    assert len(Store().list('artifacts')) == 1


@pytest.mark.parametrize('legacy_key', [False, True], ids=['current', 'legacy'])
def test_manual_run_id_is_idempotent_per_schedule(offline_routine_client, legacy_key):
    first_project, first_routine, first_schedule = routine_schedule(offline_routine_client)
    second_project, second_routine, second_schedule = routine_schedule(offline_routine_client)
    assert first_project['project_id'] != second_project['project_id']
    assert first_schedule['schedule_id'] != second_schedule['schedule_id']

    manual_run_id = 'daily-report'
    db = Store()
    first_run = r.execute_schedule(first_schedule['schedule_id'], manual_run_id=manual_run_id)
    if legacy_key:
        db.update('schedule_runs', first_run['run_id'], {'dedupe_key': f'manual:{manual_run_id}'})
    second_run = r.execute_schedule(second_schedule['schedule_id'], manual_run_id=manual_run_id)
    first_retry = r.execute_schedule(first_schedule['schedule_id'], manual_run_id=manual_run_id)
    second_retry = r.execute_schedule(second_schedule['schedule_id'], manual_run_id=manual_run_id)

    for project, routine, schedule, run, retry in (
        (first_project, first_routine, first_schedule, first_run, first_retry),
        (second_project, second_routine, second_schedule, second_run, second_retry),
    ):
        project_id = project['project_id']
        schedule_id = schedule['schedule_id']
        assert run['project_id'] == project_id
        assert run['routine_id'] == routine['routine_id']
        assert run['schedule_id'] == schedule_id
        assert run['status'] == 'SUCCEEDED'
        assert run['manual_run_id'] == manual_run_id

        for field in ('project_id', 'schedule_id', 'run_id', 'artifact_id', 'notification_id', 'outbox_id'):
            assert retry[field] == run[field]

        saved_run, = db.list('schedule_runs', 'project_id', project_id)
        artifact, = db.list('artifacts', 'project_id', project_id)
        notification, = db.list('notifications', 'project_id', project_id)
        outbox, = db.list('outbox', 'project_id', project_id)
        assert saved_run['run_id'] == run['run_id']
        assert artifact['artifact_id'] == run['artifact_id']
        assert artifact['attempt_id'] == f"routine:{run['run_id']}"
        report_path = Path(os.environ['CEO_AGENT_ARTIFACTS']) / f"{artifact['artifact_id']}.json"
        assert json.loads(report_path.read_text(encoding='utf-8'))['project_id'] == project_id
        assert notification['notification_id'] == run['notification_id']
        assert notification['source_ref'] == run['run_id']
        assert outbox['outbox_id'] == run['outbox_id']
        assert outbox['notification_id'] == notification['notification_id']

        report_events = [event for event in db.events(project_id)['items']
                         if event['event_type'] == 'REPORT_GENERATED']
        report_event, = report_events
        assert report_event['project_id'] == project_id
        assert report_event['payload']['run_id'] == run['run_id']
        assert report_event['payload']['artifact_id'] == artifact['artifact_id']
        assert report_event['payload']['outbox_id'] == outbox['outbox_id']

    for table in ('schedule_runs', 'artifacts', 'notifications', 'outbox'):
        assert len(db.list(table)) == 2
    assert len(list(Path(os.environ['CEO_AGENT_ARTIFACTS']).glob('*.json'))) == 2


def test_manual_trigger_scope_is_the_schedule_even_for_one_routine(offline_routine_client):
    api = offline_routine_client
    _, routine, first = routine_schedule(api)
    routine_url = f"/api/v1/routines/{routine['routine_id']}"
    response = api.post(f'{routine_url}/schedules', json={
        'cron': '15 12 * * *', 'timezone': 'UTC', 'enabled': True,
        'catch_up_policy': 'run_once', 'quiet_hours': {'enabled': False},
    })
    assert response.status_code == 201, response.text
    second = response.json()
    assert first['schedule_id'] != second['schedule_id']
    payload = {'manual_run_id': 'report:today'}

    def trigger(url):
        response = api.post(url, json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    one = trigger(f"/api/v1/schedules/{first['schedule_id']}/trigger")
    two = trigger(f'{routine_url}/run')
    assert one['schedule_id'] == first['schedule_id']
    assert two['schedule_id'] == second['schedule_id']
    assert one['run_id'] != two['run_id']
    assert trigger(f"/api/v1/schedules/{second['schedule_id']}/trigger") == two
    assert trigger(f"/api/v1/schedules/{first['schedule_id']}/trigger") == one
    assert trigger(f'{routine_url}/run') == two
    for table in ('schedule_runs', 'artifacts', 'notifications', 'outbox'):
        assert len(Store().list(table)) == 2


def test_long_manual_id_is_preserved_without_growing_the_index_key(offline_routine_client):
    _, _, schedule = routine_schedule(offline_routine_client)
    common = '每日例行报表/' * 240
    runs = []
    for suffix in ('morning', 'evening'):
        token = common + suffix
        run = r.execute_schedule(schedule['schedule_id'], manual_run_id=token)
        assert run['manual_run_id'] == token
        assert len(run['dedupe_key'].encode('utf-8')) <= 128
        assert r.execute_schedule(schedule['schedule_id'], manual_run_id=token)['run_id'] == run['run_id']
        runs.append(run['run_id'])
    assert len(set(runs)) == 2
    assert len(Store().list('artifacts')) == 2


def test_concurrent_manual_retries_have_one_report(offline_routine_client):
    _, _, schedule = routine_schedule(offline_routine_client)
    barrier = threading.Barrier(2)

    def retry(_):
        barrier.wait(timeout=10)
        return r.execute_schedule(schedule['schedule_id'], manual_run_id='daily-report')

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(retry, range(2))
    assert first['run_id'] == second['run_id']
    for table in ('schedule_runs', 'artifacts', 'notifications', 'outbox'):
        assert len(Store().list(table)) == 1
    assert len(list(Path(os.environ['CEO_AGENT_ARTIFACTS']).glob('*.json'))) == 1


def test_interrupted_outbox_becomes_unknown_without_resend(client, monkeypatch):
    _, _, schedule = routine_schedule(client)
    run = r.execute_schedule(schedule['schedule_id'], '2026-11-18T00:17:00Z')
    db = Store()
    db.update('outbox', run['outbox_id'], {'status': 'SENDING', 'attempt_count': 1,
        'sending_at': '2026-11-18T00:17:00Z'})
    calls = []
    monkeypatch.setattr(r.ntfy, 'publish', lambda *a: calls.append(a))
    r.process_notifications('2026-11-18T01:17:00Z')
    assert calls == []
    assert db.get('outbox', run['outbox_id'])['status'] == 'UNKNOWN'
    assert db.get('notifications', run['notification_id'])['status'] == 'UNKNOWN'
    r.process_notifications('2026-11-18T02:17:00Z')
    assert calls == []


@pytest.mark.parametrize('cron,start,expected', [
    ('30 2 * * *', '2026-03-08T06:00:00+00:00', '2026-03-09T06:30:00+00:00'),
    ('30 1 * * *', '2026-11-01T05:30:00+00:00', '2026-11-01T06:30:00+00:00'),
])
def test_real_iana_dst(cron, start, expected):
    assert r.next_cron(cron, datetime.fromisoformat(start), 'America/New_York').isoformat() == expected


def test_disabled_schedule_still_validates_cron(client):
    _, routine, _ = routine_schedule(client)
    response = client.post('/api/v1/routines/'+routine['routine_id']+'/schedules', json={'cron': 'bad cron', 'enabled': False})
    assert response.status_code == 422


def test_concurrent_occurrence_has_one_writer(client):
    _, _, schedule = routine_schedule(client)
    barrier = threading.Barrier(2)
    def run():
        barrier.wait()
        return r.execute_schedule(schedule['schedule_id'], '2026-11-18T00:17:00Z')
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert results[0]['run_id'] == results[1]['run_id']
    assert all(len(Store().list(table)) == 1 for table in ('schedule_runs','artifacts','notifications','outbox'))


def test_ambiguous_delivery_failure_does_not_retry(client, monkeypatch):
    _, _, schedule = routine_schedule(client)
    run = r.execute_schedule(schedule['schedule_id'], '2026-11-18T00:17:00Z')
    monkeypatch.setattr(r.ntfy, 'publish', lambda *_: {'status': 'failed', 'error': 'TimeoutError'})
    r.process_notifications('2026-11-18T00:18:00Z')
    assert Store().get('outbox', run['outbox_id'])['status'] == 'UNKNOWN'
    r.process_notifications('2026-11-18T01:18:00Z')
    assert Store().get('outbox', run['outbox_id'])['attempt_count'] == 1


def test_dense_backlog_does_not_reparse_cron_per_occurrence(client,monkeypatch):
    _,_,schedule=routine_schedule(client)
    Store().update('schedules',schedule['schedule_id'],{'cron':'* * * * *','timezone':'UTC',
        'next_run_at':'2026-11-17T00:00:00Z','catch_up_policy':'run_once'})
    monkeypatch.setattr(r,'now',lambda:datetime(2026,11,18,tzinfo=timezone.utc))
    original=r.next_cron
    calls=[]
    def counted(*args):
        calls.append(args)
        assert len(calls)<=3,'dense catch-up must not rescan a whole date for each minute'
        return original(*args)
    monkeypatch.setattr(r,'next_cron',counted)
    r.run_due_schedules()
    assert len(Store().list('schedule_runs'))==1
    event=[item for item in Store().audit(schedule['project_id'])['events'] if item['event_type']=='SCHEDULE_CATCH_UP'][-1]
    assert event['payload']['due_count']==1441


def test_report_insert_failure_preserves_original_error_and_leaves_no_files(client,monkeypatch):
    _,_,schedule=routine_schedule(client)
    original=Store.insert
    def failed(db,table,item):
        if table=='schedule_runs':raise RuntimeError('injected insertion failure')
        return original(db,table,item)
    monkeypatch.setattr(Store,'insert',failed)
    with pytest.raises(RuntimeError,match='injected insertion failure'):
        r.execute_schedule(schedule['schedule_id'],'2026-11-18T00:17:00Z')
    assert not Store().list('schedule_runs') and not Store().list('artifacts')
    assert not list(Path(os.environ['CEO_AGENT_ARTIFACTS']).glob('*'))


@pytest.mark.parametrize('failure', ['second_insert', 'schedule_update', 'catch_up_event'])
def test_replay_batch_rollback_preserves_existing_report_and_removes_new_files(client, monkeypatch, failure):
    _, _, schedule = routine_schedule(client)
    db = Store()
    db.update('schedules', schedule['schedule_id'], {
        'timezone': 'UTC', 'next_run_at': '2026-11-16T08:17:00+00:00',
        'catch_up_policy': 'replay_all', 'max_catch_up_runs': 3,
    })
    # The first occurrence already exists and must survive a later batch failure.
    r.execute_schedule(schedule['schedule_id'], '2026-11-16T08:17:00Z')
    tables = ('schedules', 'schedule_runs', 'artifacts', 'notifications', 'outbox')
    before = {table: db.list(table) for table in tables}
    events = db.audit(schedule['project_id'])['events']
    root = Path(os.environ['CEO_AGENT_ARTIFACTS'])
    files = {path: path.read_bytes() for path in root.glob('*')}
    monkeypatch.setattr(r, 'now', lambda: datetime(2026, 11, 18, 9, tzinfo=timezone.utc))
    insert, update, event = Store.insert, Store.update, Store.event
    inserts = []
    def fail_insert(store, table, item):
        if table == 'schedule_runs':
            inserts.append(item)
            if failure == 'second_insert' and len(inserts) == 2:
                raise RuntimeError('injected batch failure')
        return insert(store, table, item)
    def fail_update(store, table, *args, **kwargs):
        if failure == 'schedule_update' and table == 'schedules':
            raise RuntimeError('injected batch failure')
        return update(store, table, *args, **kwargs)
    def fail_event(store, project_id, event_type, *args, **kwargs):
        if failure == 'catch_up_event' and event_type == 'SCHEDULE_CATCH_UP':
            raise RuntimeError('injected batch failure')
        return event(store, project_id, event_type, *args, **kwargs)
    monkeypatch.setattr(Store, 'insert', fail_insert)
    monkeypatch.setattr(Store, 'update', fail_update)
    monkeypatch.setattr(Store, 'event', fail_event)
    with pytest.raises(RuntimeError, match='injected batch failure'):
        r.run_due_schedules()
    assert {table: db.list(table) for table in tables} == before
    assert db.audit(schedule['project_id'])['events'] == events
    assert {path: path.read_bytes() for path in root.glob('*')} == files


def test_concurrent_senders_publish_once_and_late_receipt_cannot_overwrite_unknown(client,monkeypatch):
    _,_,schedule=routine_schedule(client)
    run=r.execute_schedule(schedule['schedule_id'],'2026-11-18T00:17:00Z')
    sending,release=threading.Event(),threading.Event()
    calls=[]
    def publish(*args):
        calls.append(args)
        sending.set()
        assert release.wait(5)
        return {'status':'sent','id':'late'}
    monkeypatch.setattr(r.ntfy,'publish',publish)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(r.process_notifications,'2026-11-18T00:18:00Z')
        try:
            assert sending.wait(5)
            r.process_notifications('2026-11-18T00:18:01Z')
            r.process_notifications('2026-11-18T00:19:00Z')
        finally:release.set()
        first.result()
    assert len(calls)==1
    assert Store().get('outbox',run['outbox_id'])['status']=='UNKNOWN'
    assert any(item['event_type']=='NOTIFICATION_LATE_RECEIPT' for item in Store().audit(schedule['project_id'])['events'])


def test_pause_during_catchup_scan_prevents_commit(client,monkeypatch):
    _,_,schedule=routine_schedule(client)
    Store().update('schedules',schedule['schedule_id'],{'timezone':'UTC','next_run_at':'2026-11-18T08:17:00Z'})
    monkeypatch.setattr(r,'now',lambda:datetime(2026,11,18,9,tzinfo=timezone.utc))
    original=r.cron_occurrences
    def pause_during_scan(*args,**kwargs):
        Store().insert('settings',{'setting_id':'execution','enabled':False})
        yield from original(*args,**kwargs)
    # Only intercept the initial scan, then restore before next_run is computed.
    def intercept(*args,**kwargs):
        monkeypatch.setattr(r,'cron_occurrences',original)
        yield from pause_during_scan(*args,**kwargs)
    monkeypatch.setattr(r,'cron_occurrences',intercept)
    assert r.run_due_schedules()==[]
    assert not Store().list('schedule_runs')
