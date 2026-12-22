"""Real Coordinator/Kernel transaction and API boundary integration tests."""
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('CEO_AGENT_DB', str(tmp_path / 'gateway.sqlite3'))
    monkeypatch.setenv('CEO_AGENT_ARTIFACTS', str(tmp_path / 'artifacts'))
    return tmp_path


def test_nested_store_transaction_remains_atomic(isolated):
    db = Store()
    with pytest.raises(RuntimeError):
        with db.transaction():
            with db.transaction():
                db.insert('settings', {'setting_id': 'inner'})
            db.insert('settings', {'setting_id': 'outer'})
            raise RuntimeError('rollback both')
    assert db.list('settings') == []


def test_gateway_crash_safe_idempotency_and_invalid_plan_no_effect(isolated):
    from services.control_plane.coordinator_gateway import KernelGateway
    gateway = KernelGateway(Store())
    payload = {'title': '中文项目', 'goal': '有证据的业务目标', 'plan': {'tasks': [{'title': 'first', 'dependencies': [1]}]}}
    with pytest.raises(HTTPException) as rejected:
        gateway.call('project', payload, 'invalid')
    assert rejected.value.status_code == 422
    assert Store().list('projects') == []
    payload['plan'] = {'tasks': [{'title': '分析', 'description': '来自宿主的规划'}]}
    saved = gateway.call('project', payload, 'same-command')
    assert KernelGateway(Store()).call('project', payload, 'same-command') == saved
    assert len(Store().list('projects')) == len(Store().list('tasks')) == 1
    with pytest.raises(HTTPException) as conflict:
        gateway.call('project', {**payload, 'title': 'different'}, 'same-command')
    assert conflict.value.status_code == 409
    assert Store().list('attempts') == []


def test_gateway_shared_transaction_rollback_and_read_only_whitelist(isolated):
    from services.control_plane.coordinator_gateway import KernelGateway
    db = Store(); gateway = KernelGateway(db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            gateway.call('project', {'title': 'rollback', 'goal': 'rollback'}, 'rollback')
            raise RuntimeError('response write failed')
    assert db.list('projects') == db.list('coordinator_commands') == []
    with pytest.raises(HTTPException):
        gateway.call('tool_call', {'tool': 'shell', 'command': 'danger'}, 'denied')


def test_real_coordinator_project_reply_and_restart(isolated):
    app = create_app()
    with TestClient(app) as client:
        session = client.post('/api/v2/coordinator/sessions', json={'harness': 'codex', 'provider_session_id': 'integration-session'})
        assert session.status_code == 200, session.text
        sid = session.json()['session_id']
        thread = client.post('/api/v2/coordinator/threads', json={'session_id': sid}).json()
        message = client.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': thread['thread_id'], 'content': '创建复杂目标', 'dedupe_key': 'goal'})
        assert message.status_code == 503
        mid = message.json()['detail']['message_id']
        body = {'session_id': sid, 'content': '已提交规划，未经人工抽验。', 'dedupe_key': 'response', 'proposal': {'route': 'project', 'reason': '复杂目标', 'payload': {'title': '集成项目', 'goal': '完成分析', 'plan': {'tasks': [{'title': '分析'}]}}}}
        reply = client.post(f'/api/v2/coordinator/messages/{mid}/respond', json=body)
        assert reply.status_code == 200, reply.text
        assert client.post(f'/api/v2/coordinator/messages/{mid}/respond', json=body).json() == reply.json()
    with TestClient(create_app()) as restarted:
        assert len(restarted.get(f'/api/v2/coordinator/threads/{thread["thread_id"]}').json()['messages']) == 2
        brief = restarted.get('/api/v2/coordinator/briefing').json()
        assert len(brief['projects']) == 1
        assert brief['projects'][0]['project_id'] == reply.json()['effect']['project_id']
        kickoff = reply.json()['effect']['metadata']['kickoff_report']
        assert kickoff['template'] == 'kickoff-v2'
        assert restarted.get(kickoff['url']).status_code == 200


def test_gateway_decision_pending_and_schedule_owned(isolated):
    from services.control_plane.coordinator_gateway import KernelGateway
    gateway = KernelGateway(Store())
    project = gateway.call('project', {'title': 'p', 'goal': 'g', 'plan': {'tasks': [{'title': 't'}]}}, 'p')
    pid = project['project_id']
    decision = gateway.call('decision', {'project_id': pid, 'reason': '用户决策', 'requested_action': {'type': 'REVIEW'}}, 'd')
    assert decision['status'] == 'PENDING' and not decision['grant_id']
    assert not Store().list('grants')
    schedule = gateway.call('schedule', {'project_id': pid, 'title': '跟进', 'due_at': '2099-01-01T00:00:00+00:00'}, 's')
    assert schedule['project_id'] == pid and schedule['routine_id']
    assert len(gateway.call('snapshot', {}, 'read')['routines']) == 1
    assert not Store().list('attempts')


def test_host_message_never_invokes_configured_web_model(isolated):
    from fastapi import FastAPI
    from services.coordinator.api import build_router
    calls = []
    app = FastAPI()
    app.include_router(build_router(model=lambda context: calls.append(context) or {'content': 'web only', 'proposal': {'route': 'direct_answer', 'reason': 'web'}}))
    with TestClient(app) as client:
        sid = client.post('/api/v2/coordinator/sessions', json={'harness': 'codex', 'provider_session_id': 'host'}).json()['session_id']
        tid = client.post('/api/v2/coordinator/threads', json={'session_id': sid}).json()['thread_id']
        saved = client.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': '宿主回答', 'dedupe_key': 'host'})
        assert saved.status_code == 503
        assert calls == []


def test_structured_credentials_rejected_before_coordinator_persistence(isolated):
    with TestClient(create_app()) as client:
        response = client.patch('/api/v2/coordinator/profile', json={'preferences': {'api_key': 'synthetic-test-value'}})
        assert response.status_code == 422
        assert 'synthetic-test-value' not in response.text
        assert Store().get('coordinator_profiles', 'local-user')['preferences'] == {}


def test_environment_web_provider_is_wired_only_to_web_sessions(isolated, monkeypatch):
    from services.coordinator import web_provider
    calls = []
    monkeypatch.setattr(web_provider, 'configured_model', lambda: lambda context: calls.append(context) or {
        'content': '模型适配测试回复；未经人工抽验', 'proposal': {'route': 'direct_answer', 'reason': 'simple'}})
    with TestClient(create_app()) as client:
        assert client.get('/api/v2/coordinator/status').json()['provider_status'] == 'CONFIGURED'
        sid = client.post('/api/v2/coordinator/sessions', json={'harness': 'web', 'provider_session_id': 'browser'}).json()['session_id']
        tid = client.post('/api/v2/coordinator/threads', json={'session_id': sid}).json()['thread_id']
        reply = client.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': '你好', 'dedupe_key': 'web'})
        assert reply.status_code == 200, reply.text
        assert len(calls) == 1 and reply.json()['route'] == 'direct_answer'
        assert Store().list('projects') == []
