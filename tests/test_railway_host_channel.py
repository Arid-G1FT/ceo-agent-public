"""Project- and proof-bound host requests on disposable Railway SQLite."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from services.control_plane import cloud_dashboard
from services.control_plane.railway import create_cloud_app
from services.control_plane.store import Store


API = '/dashboard/api'
PROOF = {'X-CEO-Host-Proof': 'a' * 64}
OTHER_PROOF = {'X-CEO-Host-Proof': 'b' * 64}
ORIGIN = cloud_dashboard.ORIGIN


@pytest.fixture
def env(tmp_path, monkeypatch):
    key = 'synthetic-dashboard-owner'
    monkeypatch.setenv('CEO_AGENT_ADMIN_KEY_SHA256', hashlib.sha256(key.encode()).hexdigest())
    monkeypatch.setenv('CEO_AGENT_DB', str(tmp_path / 'fixture.sqlite3'))
    monkeypatch.setenv('CEO_AGENT_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('CEO_AGENT_AUTH_REQUIRED', '0')
    monkeypatch.setenv('CEO_AGENT_LEDGER', str(tmp_path / 'fixture-usage.json'))
    monkeypatch.delenv('RAILWAY_ENVIRONMENT_ID', raising=False)
    project, foreign = str(uuid4()), str(uuid4())
    for pid in (project, foreign):
        Store().insert('projects', {'project_id': pid, 'title': 'Synthetic project', 'status': 'ACTIVE'})
    application = create_cloud_app()
    with TestClient(application, base_url=ORIGIN) as host, TestClient(application, base_url=ORIGIN) as browser:
        yield host, browser, {'Authorization': 'Bearer ' + key, 'Origin': ORIGIN}, project, foreign


def operation(project, action='subscribe_events', **fields):
    return {'project_id': project, 'host': 'dsh', 'action': action, 'request_id': str(uuid4()), **fields}


def host_request(client, fields, headers=PROOF):
    return client.post(API + '/host/request', json=fields, headers=headers)


def request_path(fields, operation=None):
    suffix = '/' + operation if operation else ''
    return f'{API}/host/requests/{fields["request_id"]}{suffix}?project_id={fields["project_id"]}'


def exchange(browser, auth, link):
    ticket = urlsplit(link).fragment.removeprefix('ticket=')
    return browser.post(API + '/exchange', headers=auth, json={'ticket': ticket})


def confirm(browser, auth, fields, operation='confirm'):
    return browser.post(request_path(fields, operation), headers=auth, json={})


def test_anonymous_requests_are_scope_bound_and_do_not_disclose_existence(env):
    host, _, _, project, foreign = env
    fields = operation(project, cursor=7)
    initial = host_request(host, fields).json()
    unknown = host_request(host, operation(str(uuid4()), cursor=7)).json()
    for response in (initial, unknown):
        assert set(response) == {'status', 'project_id', 'action', 'request_id', 'url'}
        assert response['status'] == 'AWAITING_OWNER'
        location = urlsplit(response['url'])
        assert location.scheme + '://' + location.netloc == ORIGIN
        assert location.path == '/dashboard/'
        assert parse_qs(location.query) == {'host_request': [response['request_id']]}
        assert location.fragment.startswith('ticket=' + response['project_id'] + '.')
        assert location.fragment.split('.')[2] == response['request_id'].replace('-', '')
        assert PROOF['X-CEO-Host-Proof'] not in response['url']
    assert host_request(host, {**fields, 'resume': True}).json() == initial
    for patch in ({'project_id': foreign}, {'host': 'codex'}, {'action': 'get_handoff', 'cursor': 7}, {'cursor': 8}):
        attempt = {**fields, **patch}
        if attempt['action'] == 'get_handoff':
            del attempt['cursor']
        assert host_request(host, attempt).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, fields, OTHER_PROOF).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, operation(project, resume=True)).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, fields, {}).status_code == 422
    assert host_request(host, fields, {'X-CEO-Host-Proof': 'A' * 64}).status_code == 422
    for values in ({'cursor': True}, {'cursor': 2**53}, {'cursor': -1}, {'resume': 'true'}, {'url': 'external'}):
        assert host_request(host, {**fields, **values}).status_code == 422
    assert host_request(host, operation(project, 'get_handoff', cursor=0)).status_code == 422


def test_owner_consent_reuses_only_project_host_proof_reads_and_projects_records(env):
    host, browser, auth, project, foreign = env
    db = Store()
    db.event(project, 'FIXTURE_UPDATE', {'payload': 'test-token-private'}, str(uuid4()))
    db.event(foreign, 'FOREIGN_UPDATE', {}, str(uuid4()))
    handoff = str(uuid4())
    db.insert('handoffs', {
        'handoff_id': handoff, 'task_id': str(uuid4()), 'node_id': str(uuid4()), 'project_id': project,
        'packet': {'task': {'title': 'Carry forward', 'status': 'READY'}, 'contract': {'scope': 'Inspect evidence'},
                   'attempts': [{'fencing_token': 'test-fence-private'}], 'remaining_budget': {'total': 999999},
                   'open_questions': ['Check one source', 'password: fabricated-sensitive'],
                   'context_manifest': {'session_id': 'private fixture'}},
    })
    fields = operation(project)
    launch = host_request(host, fields).json()
    scope = exchange(browser, auth, launch['url'])
    assert scope.status_code == 200
    assert browser.get(request_path(fields)).json() == {
        'status': 'AWAITING_OWNER', 'request_id': fields['request_id'], 'project_id': project,
        'host': 'dsh', 'action': 'subscribe_events',
    }
    assert confirm(browser, {'Origin': ORIGIN}, fields).status_code == 401
    assert confirm(browser, {**auth, 'Origin': 'https://other.invalid'}, fields).status_code == 403
    assert confirm(host, auth, fields).status_code == 401
    assert browser.get(request_path({**fields, 'project_id': foreign})).status_code == 401
    assert confirm(browser, auth, fields).json()['status'] == 'OK'
    result = host_request(host, {**fields, 'resume': True}).json()['result']
    assert len(result['items']) == 1
    assert set(result['items'][0]) == {'event_id', 'cursor', 'event_type', 'created_at'}
    assert result['next_cursor'] == result['latest_cursor'] == result['items'][0]['cursor']
    assert result['items'][0]['event_type'] == 'FIXTURE_UPDATE'
    package = host_request(host, operation(project, 'get_handoff')).json()['result']['items'][0]
    assert package['handoff_id'] == handoff and package['task_title'] == 'Carry forward'
    assert package['open_questions'] == ['Check one source']
    assert package['contract']['scope'] == 'Inspect evidence'
    assert not ({'attempts', 'remaining_budget', 'context_manifest', 'fencing_token'} & package.keys())
    for marker in ('test-fence-private', 'fabricated-sensitive', '999999', 'private fixture'):
        assert marker not in str(package)
    assert host_request(host, operation(project, host='codex')).json()['status'] == 'AWAITING_OWNER'
    assert host_request(host, operation(foreign)).json()['status'] == 'AWAITING_OWNER'
    assert host_request(host, operation(project), OTHER_PROOF).json()['status'] == 'AWAITING_OWNER'


def test_writes_require_every_named_owner_confirmation_and_commit_only_once(env):
    host, browser, auth, project, _ = env
    fields = operation(project, 'pause_project')
    launch = host_request(host, fields).json()
    assert exchange(browser, auth, launch['url']).status_code == 200
    assert Store().get('projects', project)['status'] == 'ACTIVE'
    assert browser.post(request_path(fields, 'confirm'), headers=auth, json={'action': 'resume_project'}).status_code == 422
    barrier = Barrier(2, timeout=5)

    def confirm_same(_):
        barrier.wait()
        return confirm(browser, auth, fields).json()['status']

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(confirm_same, range(2))) == ['OK', 'OK']
    assert host_request(host, {**fields, 'resume': True}).json()['result'] == {'project_id': project, 'status': 'PAUSED'}
    assert [item['event_type'] for item in Store().events(project)['items']] == ['PROJECT_PAUSED']
    resumed = operation(project, 'resume_project')
    pending = host_request(host, resumed).json()
    assert pending['status'] == 'AWAITING_OWNER'
    assert exchange(browser, auth, pending['url']).status_code == 200
    assert confirm(browser, auth, resumed, 'deny').json()['status'] == 'DENIED'
    assert confirm(browser, auth, resumed).json()['status'] == 'DENIED'
    assert host_request(host, {**resumed, 'resume': True}).json()['status'] == 'DENIED'
    assert Store().get('projects', project)['status'] == 'PAUSED'
    accepted = operation(project, 'resume_project')
    pending = host_request(host, accepted).json()
    assert pending['status'] == 'AWAITING_OWNER'
    assert exchange(browser, auth, pending['url']).status_code == 200
    assert confirm(browser, auth, accepted).json()['status'] == 'OK'
    assert host_request(host, {**accepted, 'resume': True}).json()['result']['status'] == 'ACTIVE'
    assert [item['event_type'] for item in Store().events(project)['items']] == ['PROJECT_PAUSED', 'PROJECT_RESUMED']
    assert Store().get('settings', 'execution')['enabled'] is False


def test_expired_requests_and_read_grants_fail_closed(env, monkeypatch):
    host, browser, auth, project, _ = env
    now = [100]
    real_wall = cloud_dashboard.time.time
    monkeypatch.setattr(cloud_dashboard, 'time', SimpleNamespace(time=real_wall, monotonic=lambda: now[0]))
    read = operation(project)
    pending = host_request(host, read).json()
    assert exchange(browser, auth, pending['url']).status_code == 200
    assert confirm(browser, auth, read).json()['status'] == 'OK'
    write = operation(project, 'pause_project')
    assert host_request(host, write).json()['status'] == 'AWAITING_OWNER'
    now[0] += 121
    assert confirm(browser, auth, write).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, write).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, {**write, 'resume': True}).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert Store().get('projects', project)['status'] == 'ACTIVE'
    now[0] += 780
    assert host_request(host, {**read, 'resume': True}).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, operation(project)).json()['status'] == 'AWAITING_OWNER'


def test_missing_project_decision_and_handoff_lists_return_404(env):
    host, _, auth, project, _ = env
    missing = str(uuid4())
    assert host.get('/api/v1/decisions', params={'project_id': missing}, headers=auth).status_code == 404
    assert host.get(f'/api/v1/projects/{missing}/handoffs', headers=auth).status_code == 404
    assert host.get('/api/v1/decisions', params={'project_id': project}, headers=auth).json() == []
    assert host.get(f'/api/v1/projects/{project}/handoffs', headers=auth).json() == []


def test_read_receipt_is_closed_if_its_project_disappears(env):
    host, browser, auth, project, _ = env
    fields = operation(project)
    launch = host_request(host, fields).json()['url']
    assert exchange(browser, auth, launch).status_code == 200
    assert confirm(browser, auth, fields).json()['status'] == 'OK'
    db = Store()
    with db.connect() as connection:
        connection.execute('DELETE FROM projects WHERE id=?', (project,))
    read = host_request(host, {**fields, 'resume': True}).json()
    assert read['status'] == 'EXPIRED_OR_UNKNOWN' and 'result' not in read
    assert host_request(host, operation(project)).json()['status'] == 'AWAITING_OWNER'


def test_uncertain_write_is_never_retried(env, caplog):
    _, _, auth, project, _ = env
    writes = []

    def uncertain(project_id, pause):
        writes.append((project_id, pause))
        Store().update('projects', project_id, {'status': 'PAUSED'})
        raise RuntimeError('Bearer fabricated-sensitive')

    app = FastAPI()
    app.mount('/dashboard', cloud_dashboard.build_dashboard(
        lambda request: request.headers.get('Authorization') == auth['Authorization'],
        None, None, set_project_pause=uncertain))
    with TestClient(app, base_url=ORIGIN) as host, TestClient(app, base_url=ORIGIN) as browser:
        fields = operation(project, 'pause_project')
        assert exchange(browser, auth, host_request(host, fields).json()['url']).status_code == 200
        assert confirm(browser, auth, fields).json()['status'] == 'EXPIRED_OR_UNKNOWN'
        assert host_request(host, {**fields, 'resume': True}).json()['status'] == 'EXPIRED_OR_UNKNOWN'
        assert confirm(browser, auth, fields).json()['status'] == 'EXPIRED_OR_UNKNOWN'
        assert writes == [(project, True)]
        assert 'fabricated-sensitive' not in caplog.text


def test_plain_launch_does_not_consume_host_capacity(env, monkeypatch):
    host, _, _, project, _ = env
    monkeypatch.setattr(cloud_dashboard, 'HOST_CAPACITY', 1)
    for _ in range(2):
        assert host.post(API + '/launch', json={'project_id': project}).status_code == 200
    accepted = operation(project)
    assert host_request(host, accepted).json()['status'] == 'AWAITING_OWNER'
    assert host_request(host, operation(project)).status_code == 429
    assert host_request(host, {**accepted, 'resume': True}).json()['status'] == 'AWAITING_OWNER'
    assert host.post(API + '/launch', json={'project_id': project}).status_code == 200


def test_owner_bearer_and_other_same_project_tickets_cannot_swap_the_named_request(env, monkeypatch):
    host, browser, auth, project, _ = env
    first, second = operation(project, 'pause_project'), operation(project, 'resume_project')
    first_url = host_request(host, first).json()['url']
    second_url = host_request(host, second).json()['url']
    original_secrets = cloud_dashboard.secrets
    monkeypatch.setattr(cloud_dashboard, 'secrets', SimpleNamespace(
        token_hex=lambda _: first['request_id'].replace('-', ''), token_urlsafe=original_secrets.token_urlsafe))
    plain = host.post(API + '/launch', json={'project_id': project}).json()['url']
    monkeypatch.setattr(cloud_dashboard, 'secrets', original_secrets)
    assert urlsplit(plain).fragment.split('.')[2] == first['request_id'].replace('-', '')
    assert exchange(browser, auth, plain).status_code == 200
    assert browser.get(request_path(first)).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert confirm(browser, auth, first).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    receipt = exchange(browser, auth, first_url)
    assert receipt.status_code == 200
    bound_cookie = [cookie.lower() for cookie in receipt.headers.get_list('set-cookie')
                    if f'/dashboard/api/host/requests/{first["request_id"]}' in cookie]
    assert len(bound_cookie) == 1 and all(flag in bound_cookie[0] for flag in ('httponly', 'secure', 'samesite=strict'))
    assert browser.get(request_path(first)).json()['action'] == 'pause_project'
    assert browser.get(request_path(second)).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert confirm(browser, auth, second, 'deny').json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, {**second, 'resume': True}).json()['status'] == 'AWAITING_OWNER'
    assert confirm(browser, auth, first).json()['status'] == 'OK'
    assert exchange(browser, auth, second_url).status_code == 200
    # Two same-project tabs in one browser share a cookie jar, but their named bindings remain independent.
    assert browser.get(request_path(first)).json()['status'] == 'OK'
    assert browser.get(request_path(second)).json()['action'] == 'resume_project'
    assert confirm(browser, auth, second).json()['status'] == 'OK'
    assert [item['event_type'] for item in Store().events(project)['items']] == ['PROJECT_PAUSED', 'PROJECT_RESUMED']


def test_anonymous_capacity_expires_at_two_minutes_without_blocking_existing_authority(env, monkeypatch):
    host, browser, auth, project, _ = env
    monkeypatch.setattr(cloud_dashboard, 'HOST_CAPACITY', 1)
    now = [100]
    wall = cloud_dashboard.time.time
    monkeypatch.setattr(cloud_dashboard, 'time', SimpleNamespace(time=wall, monotonic=lambda: now[0]))
    read = operation(project)
    assert exchange(browser, auth, host_request(host, read).json()['url']).status_code == 200
    assert confirm(browser, auth, read).json()['status'] == 'OK'
    stalled = operation(project, 'pause_project')
    pending = host_request(host, stalled, OTHER_PROOF).json()
    assert pending['status'] == 'AWAITING_OWNER'
    assert host_request(host, operation(project, 'pause_project'), OTHER_PROOF).status_code == 429
    assert host_request(host, operation(project, 'get_handoff')).json()['status'] == 'OK'
    assert host_request(host, {**read, 'resume': True}).json()['status'] == 'OK'
    now[0] += 120
    assert exchange(browser, auth, pending['url']).status_code in (401, 404)
    assert host_request(host, {**stalled, 'resume': True}, OTHER_PROOF).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    assert host_request(host, stalled, OTHER_PROOF).json()['status'] == 'EXPIRED_OR_UNKNOWN'
    fresh = operation(project, 'pause_project')
    assert host_request(host, fresh, OTHER_PROOF).json()['status'] == 'AWAITING_OWNER'


def test_anonymous_peer_quota_ignores_forwarded_headers(env, monkeypatch):
    host, _, _, project, _ = env
    monkeypatch.setattr(cloud_dashboard, 'HOST_PEER_CAPACITY', 1, raising=False)
    first = host_request(host, operation(project), {**PROOF, 'X-Forwarded-For': '203.0.113.1'})
    second = host_request(host, operation(project), {**OTHER_PROOF, 'X-Forwarded-For': '203.0.113.2'})
    assert first.json()['status'] == 'AWAITING_OWNER'
    assert second.status_code == 429
