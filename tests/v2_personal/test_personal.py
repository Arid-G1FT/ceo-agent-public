import copy
import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from packages.contracts.schemas import now
from packages.contracts.v2_mock import MockKernel
from services.control_plane.store import Store
from services.coordinator.api import build_router


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('CEO_AGENT_DB', str(tmp_path / 'personal.sqlite3'))
    kernel = MockKernel()
    def client(model=None):
        app = FastAPI()
        app.include_router(build_router(kernel, model))
        return TestClient(app)
    return client, kernel, Store()


def session(client, harness='codex', native='host-1'):
    response = client.post('/api/v2/coordinator/sessions', json={'harness': harness, 'provider_session_id': native})
    assert response.status_code == 200, response.text
    return response.json()['session_id']


def thread(client, sid):
    return client.post('/api/v2/coordinator/threads', json={'session_id': sid, 'title': '持续对话'}).json()['thread_id']


def message(client, sid, tid, key='m1', content='请回答一个简单问题'):
    result = client.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': content, 'dedupe_key': key})
    assert result.status_code in (200, 503), result.text
    body = result.json()
    return body.get('message_id') or body['detail']['message_id']


def respond(client, sid, mid, route='direct_answer', payload=None, key='r1', content='宿主实际生成的中文回答'):
    return client.post(f'/api/v2/coordinator/messages/{mid}/respond', json={'session_id': sid, 'content': content, 'proposal': {'route': route, 'reason': '按明确用户意图', 'payload': payload or {}}, 'dedupe_key': key})


def memory(client, statement='使用中文', key='language', origin='user', **extra):
    return client.post('/api/v2/coordinator/memories', json={'normalized_key': key, 'statement': statement, 'origin': origin, 'source_refs': [{'type': 'user_input', 'ref': 'explicit-preference'}], **extra})


def test_identity_history_restart_and_simple_request(env):
    make, kernel, _ = env
    c = make(); sid = session(c); other = session(c, 'dsh', 'host-2')
    assert sid == session(c)
    assert c.post('/api/v2/coordinator/sessions', json={'harness': 'web', 'provider_session_id': 'browser'}).json()['coordinator_id'] == 'chief-of-staff'
    tid = thread(c, sid); mid = message(c, sid, tid)
    assert respond(c, other, mid).status_code == 200
    history = make().get(f'/api/v2/coordinator/threads/{tid}').json()['messages']
    assert [m['role'] for m in history] == ['user', 'assistant']
    assert history[1]['source_session_id'] == other
    assert history[1]['content'] == '宿主实际生成的中文回答'
    assert kernel.project_count == 0
    assert make().get('/api/v2/coordinator/threads', params={'session_id': other}).json()['items'][0]['thread_id'] == tid


def test_unconfigured_web_and_model_only_on_message(env):
    make, kernel, _ = env
    calls = []
    def model(context):
        calls.append(context)
        return {'content': '当前模型生成的回答', 'proposal': {'route': 'direct_answer', 'reason': '简单回答', 'payload': {}}}
    c = make(model)
    c.get('/api/v2/coordinator/briefing'); c.get('/api/v2/coordinator/profile')
    assert calls == []
    sid = session(c, 'web'); tid = thread(c, sid)
    mid = message(c, sid, tid)
    assert len(calls) == 1
    assert calls[0]['messages'][-1]['content'] == '请回答一个简单问题'
    assert c.get(f'/api/v2/coordinator/threads/{tid}').json()['messages'][-1]['content'] == '当前模型生成的回答'
    message(c, sid, tid)
    assert len(calls) == 1
    unconfigured = make(); mid2 = message(unconfigured, sid, tid, key='m2')
    assert respond(unconfigured, sid, mid2).status_code == 403
    assert kernel.project_count == 0


@pytest.mark.parametrize('route,payload,action', [
    ('direct_answer', {}, None), ('memory_query', {'query': '中文'}, None),
    ('tool_call', {'tool': 'status'}, 'tool_call'),
    ('project', {'title': '研究简报', 'goal': '制定明确计划'}, 'project'),
    ('schedule', {'title': '提醒', 'due_at': '2099-11-18T00:00:00Z'}, None),
    ('decision', {'project_id': 'p1', 'reason': '需要确认', 'requested_action': {'type': 'plan'}}, 'decision'),
])
def test_six_routes(env, route, payload, action):
    make, kernel, _ = env; c = make(); sid = session(c); tid = thread(c, sid)
    result = respond(c, sid, message(c, sid, tid), route, payload)
    assert result.status_code == 200, result.text
    assert result.json()['route'] == route
    assert kernel.project_count == (1 if route == 'project' else 0)
    if action:
        assert kernel.calls[-1]['action'] == action


def test_route_validation_and_idempotency(env):
    make, kernel, _ = env; c = make(); sid = session(c); tid = thread(c, sid); mid = message(c, sid, tid)
    assert respond(c, sid, mid, 'tool_call', {'tool': 'shell'}).status_code == 403
    assert respond(c, sid, mid, 'project', {'title': 'x', 'goal': 'y', 'approved': True}).status_code == 422
    assert respond(c, sid, mid, payload={'hidden_action': 'project'}).status_code == 422
    good = respond(c, sid, mid, 'project', {'title': '研究', 'goal': '调研'})
    assert good.status_code == 200
    assert respond(c, sid, mid, 'project', {'title': '研究', 'goal': '调研'}).json() == good.json()
    assert respond(c, sid, mid, content='另一回答').status_code == 409
    assert kernel.project_count == 1
    response = c.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': '不同内容', 'dedupe_key': 'm1'})
    assert response.status_code == 409


def test_memory_correction_conflict_and_restart(env):
    make, _, _ = env; c = make()
    original = memory(c).json(); assert original['version'] == 1
    conflict = memory(c, '使用英文', origin='model')
    assert conflict.status_code == 409
    assert c.get('/api/v2/coordinator/memories').json()['items'][0]['statement'] == '使用中文'
    assert len(c.get('/api/v2/coordinator/memories/conflicts').json()['items']) == 1
    corrected = c.post(f"/api/v2/coordinator/memories/{original['memory_id']}/correct", json={'statement': '使用简体中文', 'expected_version': 1, 'source_refs': [{'type': 'user_input', 'ref': 'correction'}]})
    assert corrected.status_code == 200, corrected.text
    active = make().get('/api/v2/coordinator/memories').json()['items']
    assert len(active) == 1 and active[0]['origin'] == 'user_correction'
    assert active[0]['corrects_id'] == original['memory_id']
    assert active[0]['version'] == 2
    assert c.post(f"/api/v2/coordinator/memories/{original['memory_id']}/correct", json={'statement': '过期改写', 'expected_version': 1, 'source_refs': [{'ref': 'old'}]}).status_code == 409


def test_permission_filter_before_search_and_model(env):
    make, _, store = env
    store.insert('coordinator_memories', {'memory_id': 'other', 'owner_id': 'other-user', 'normalized_key': 'private', 'statement': 'inaccessible-needle', 'status': 'ACTIVE', 'sensitivity': 'public'})
    c = make(); memory(c, '过期偏好', key='expired', valid_until='2020-01-01T00:00:00Z')
    assert c.get('/api/v2/coordinator/memories', params={'query': 'inaccessible-needle'}).json()['items'] == []
    assert c.get('/api/v2/coordinator/memories', params={'owner_id': 'other-user'}).status_code == 422
    assert c.post('/api/v2/coordinator/memories/other/correct', json={'statement': '改写', 'expected_version': 1, 'source_refs': [{'ref': 'x'}]}).status_code == 404
    assert c.get('/api/v2/coordinator/memories').json()['items'] == []


@pytest.mark.parametrize('payload', ['api_key=not-a-real-key', 'Bearer synthetic-example', '密码：synthetic', '-----BEGIN PRIVATE KEY-----'])
def test_secret_rejected_without_persistence(env, payload):
    make, _, store = env; c = make(); sid = session(c); tid = thread(c, sid)
    assert c.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': payload, 'dedupe_key': 'secret'}).status_code == 422
    assert memory(c, payload).status_code == 422
    assert payload not in json.dumps(store.list('coordinator_messages') + store.list('coordinator_memories') + store.list('coordinator_commands'))


def test_profile_triggers_gate_silence_and_watchdog(env):
    make, kernel, store = env; calls = []
    c = make(lambda context: calls.append(context)); assert c.get('/api/v2/coordinator/profile').json()['proactive_mode'] == 'observe'
    assert c.patch('/api/v2/coordinator/profile', json={'timezone': 'invalid-zone'}).status_code == 422
    assert c.patch('/api/v2/coordinator/profile', json={'timezone': 'Asia/Shanghai', 'proactive_mode': 'assist'}).status_code == 200
    store.insert('coordinator_schedules', {'schedule_id': 'daily', 'owner_id': 'local-user', 'title': '真实过去提醒', 'due_at': '2020-01-01T00:00:00Z', 'status': 'ACTIVE'})
    store.insert('coordinator_schedules', {'schedule_id': 'future-daily', 'owner_id': 'local-user', 'title': '真实未来提醒', 'due_at': '2099-01-01T00:00:00Z', 'status': 'ACTIVE'})
    body = {'kind': 'schedule', 'dedupe_key': 'tick-1', 'source_id': 'daily', 'fingerprint': 'unchanged', 'due_at': '2020-01-01T00:00:00Z'}
    first = c.post('/api/v2/coordinator/triggers', json=body)
    assert first.status_code == 200, first.text
    assert first.json()['gate'] == 'PASS'
    assert c.post('/api/v2/coordinator/triggers', json=body).json() == first.json()
    body['dedupe_key'] = 'tick-2'
    assert c.post('/api/v2/coordinator/triggers', json=body).json()['gate'] == 'NO_CHANGE'
    body.update(dedupe_key='future', source_id='future-daily', fingerprint='new', due_at='2099-01-01T00:00:00Z')
    assert c.post('/api/v2/coordinator/triggers', json=body).json()['gate'] == 'NOT_DUE'
    attempts = [{'attempt_id': 'stale', 'status': 'RUNNING', 'heartbeat_at': (now()-timedelta(hours=1)).isoformat()}]
    def snapshot(action, payload, command_id):
        return {'projects': [], 'decisions': [], 'routines': [], 'artifacts': [], 'reports': [], 'attempts': copy.deepcopy(attempts)}
    kernel.call = snapshot
    before = copy.deepcopy(attempts)
    assert c.post('/api/v2/coordinator/watchdog', json={}).json()['items'][0]['attempt_id'] == 'stale'
    assert attempts == before
    assert calls == []
    assert len(store.list('coordinator_open_items')) == 1


def test_briefing_preserves_project_sources_and_trust(env):
    make, kernel, store = env
    snapshot = {'projects': [{'project_id': 'p1', 'title': '项目甲', 'status': 'RUNNING'}], 'decisions': [{'decision_id': 'd1', 'status': 'PENDING'}], 'routines': [{'routine_id': 'r1', 'title': '日报'}], 'artifacts': [{'artifact_id': 'a1', 'review_status': 'PASSED'}, {'artifact_id': 'a2', 'review_status': 'PENDING'}], 'reports': [{'report_id': 'rep1'}], 'attempts': []}
    kernel.call = lambda *args: copy.deepcopy(snapshot)
    result = make().get('/api/v2/coordinator/briefing').json()
    assert result['projects'][0]['project_id'] == 'p1'
    assert result['decisions'][0]['decision_id'] == 'd1'
    assert len(result['deliveries']) == 1
    assert result['review_note'] == '未经人工抽验'
    assert store.list('coordinator_project_index')[0]['source_ref'] == {'type': 'kernel_project', 'project_id': 'p1'}
