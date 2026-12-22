from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from adapters.executors.kimi_code import provider
from packages.contracts.schemas import now
from packages.contracts.v2_mock import MockKernel
from services.control_plane.store import Store
from services.coordinator.api import build_router, run_due_triggers
from services.coordinator import core


BASE = '/api/v2/coordinator'


@pytest.fixture
def routine(tmp_path, monkeypatch):
    monkeypatch.setenv('CEO_AGENT_DB', str(tmp_path / 'routine.sqlite3'))
    monkeypatch.setenv('CEO_AGENT_WEB_PROVIDER', '')
    monkeypatch.setenv('CEO_AGENT_WEB_KIMI_ENABLED', '0')
    monkeypatch.setattr(provider, 'run_kimi', lambda *args, **kwargs: pytest.fail('real Provider forbidden'))
    kernel = MockKernel()
    snapshot = {'projects': [{'project_id': 'p1', 'title': '项目甲', 'status': 'ACTIVE', 'version': 1}],
                'decisions': [], 'routines': [], 'artifacts': [], 'reports': [], 'attempts': []}
    def call(action, payload, command_id):
        kernel.calls.append({'action': action, 'payload': payload, 'command_id': command_id})
        if action == 'snapshot':
            return deepcopy(snapshot)
        assert action == 'decision', 'Routine must never create or execute a project'
        return {'decision_id': 'pending-decision', 'status': 'PENDING', **payload}
    kernel.call = call
    model_calls = []
    def client():
        app = FastAPI()
        app.include_router(build_router(kernel, lambda context: model_calls.append(context)))
        return TestClient(app)
    c = client()
    sid = c.post(BASE+'/sessions', json={'harness': 'codex', 'provider_session_id': 'host-routine'}).json()['session_id']
    tid = c.post(BASE+'/threads', json={'session_id': sid, 'title': '持续职责'}).json()['thread_id']
    c.patch(BASE+'/profile', json={'proactive_mode': 'assist'})
    store = Store()
    schedule = store.insert('coordinator_schedules', {'owner_id': 'local-user', 'title': '跟进项目', 'due_at': (now()-timedelta(seconds=1)).isoformat(), 'status': 'ACTIVE', 'timezone': 'Asia/Shanghai'})
    trigger = run_due_triggers(kernel)['items'][0]
    return {'client': c, 'make': client, 'store': store, 'kernel': kernel, 'snapshot': snapshot,
            'session': sid, 'thread': tid, 'schedule': schedule, 'trigger': trigger, 'model_calls': model_calls}


def claim_body(r, key='claim-1', **changes):
    return {'trigger_id': r['trigger']['trigger_id'], 'session_id': r['session'], 'thread_id': r['thread'],
            'dedupe_key': key, 'lease_seconds': 30, **changes}


def claim(r, key='claim-1', **changes):
    result = r['client'].post(BASE+'/triggers/claim', json=claim_body(r, key, **changes))
    assert result.status_code == 200, result.text
    return result.json()


def assessment_body(r, order, outcome='REPORT', key='result-1', **changes):
    return {'session_id': r['session'], 'lease_id': order['lease_id'], 'fencing_token': order['fencing_token'],
            'expected_version': order['expected_version'], 'dedupe_key': key, 'outcome': outcome,
            'reason': '宿主当前模型基于给定来源判断需要汇报', 'source_refs': order['source_refs'],
            'usage': {'status': 'UNAVAILABLE'}, 'trace_id': 'actual-host-trace',
            **({'content': '项目甲仍在进行，尚无新的可信交付。'} if outcome == 'REPORT' else {}), **changes}


def submit(r, body):
    return r['client'].post(BASE+'/triggers/'+r['trigger']['trigger_id']+'/assessment', json=body)


def test_due_to_host_report_returns_to_history_and_briefing_after_restart(routine):
    r = routine
    waiting = r['client'].get(BASE+'/briefing').json()['pending_triggers']
    assert waiting[0]['semantic_status'] == 'HOST_ASSESSMENT_REQUIRED'
    order = claim(r)
    assert order['context']['projects'][0]['project_id'] == 'p1'
    assert order['context']['coordinator_id'] == 'chief-of-staff'
    result = submit(r, assessment_body(r, order))
    assert result.status_code == 200, result.text
    assert result.json()['semantic_status'] == 'REPORTED'
    assert result.json()['external_delivery_status'] == 'NOT_REQUESTED'
    reopened = r['make']()
    messages = reopened.get(BASE+'/threads/'+r['thread']).json()['messages']
    assert len(messages) == 1 and messages[0]['role'] == 'assistant'
    assert messages[0]['source_trigger_id'] == r['trigger']['trigger_id']
    assert messages[0]['source_session_id'] == r['session']
    assert messages[0]['usage']['status'] == 'UNAVAILABLE'
    briefing = reopened.get(BASE+'/briefing').json()
    assert briefing['pending_triggers'] == []
    assert briefing['routine_reports'][0]['content'] == messages[0]['content']
    assert briefing['routine_reports'][0]['source_refs'] == order['source_refs']
    assert r['model_calls'] == [] and r['kernel'].project_count == 0


def test_silent_assessment_retains_evidence_without_message_or_project(routine):
    r = routine; order = claim(r)
    response = submit(r, assessment_body(r, order, outcome='SILENT'))
    assert response.status_code == 200, response.text
    assert response.json()['semantic_status'] == 'SILENT'
    assert r['client'].get(BASE+'/threads/'+r['thread']).json()['messages'] == []
    stored = r['store'].get('coordinator_triggers', r['trigger']['trigger_id'])
    assert stored['assessment']['source_refs'] == order['source_refs']
    assert stored['notify'] is False


def test_decision_only_requests_pending_kernel_decision(routine):
    r = routine; order = claim(r)
    payload = {'project_id': 'p1', 'reason': '请求用户确认下一步', 'requested_action': {'type': 'plan_review'}}
    result = submit(r, assessment_body(r, order, outcome='DECISION', decision=payload))
    assert result.status_code == 200, result.text
    assert result.json()['semantic_status'] == 'DECISION_PENDING'
    assert result.json()['effect']['status'] == 'PENDING'
    calls = [c for c in r['kernel'].calls if c['action'] != 'snapshot']
    assert len(calls) == 1 and calls[0]['action'] == 'decision'


def test_claim_and_assessment_idempotency_reject_changed_content(routine):
    r = routine; order = claim(r)
    assert claim(r) == order
    conflict = r['client'].post(BASE+'/triggers/claim', json=claim_body(r, lease_seconds=60))
    assert conflict.status_code == 409
    body = assessment_body(r, order); first = submit(r, body)
    assert first.status_code == 200
    assert submit(r, body).json() == first.json()
    assert submit(r, {**body, 'content': '同键不同内容'}).status_code == 409
    assert len(r['store'].list('coordinator_messages')) == 1


def test_two_hosts_cannot_own_one_unexpired_trigger(routine):
    r = routine
    sid = r['client'].post(BASE+'/sessions', json={'harness': 'dsh', 'provider_session_id': 'other-host'}).json()['session_id']
    bodies = [claim_body(r), claim_body(r, key='claim-2', session_id=sid)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda body: r['client'].post(BASE+'/triggers/claim', json=body), bodies))
    assert sorted(result.status_code for result in results) == [200, 409]


def test_expired_lease_can_be_reclaimed_and_late_result_is_rejected(routine, monkeypatch):
    r = routine; old = claim(r)
    future = now()+timedelta(seconds=60)
    monkeypatch.setattr(core, 'now', lambda: future)
    current = claim(r, key='claim-after-expiry')
    assert current['fencing_token'] != old['fencing_token']
    assert submit(r, assessment_body(r, old)).status_code == 409
    assert submit(r, assessment_body(r, current)).status_code == 200


@pytest.mark.parametrize('change', ['pause', 'observe', 'profile_version', 'snapshot'])
def test_changed_authority_or_context_blocks_late_report(routine, change):
    r = routine; order = claim(r)
    if change == 'pause':
        r['client'].patch(BASE+'/schedules/'+r['schedule']['schedule_id'], json={'status': 'PAUSED'})
    elif change == 'observe':
        r['client'].patch(BASE+'/profile', json={'proactive_mode': 'observe'})
    elif change == 'profile_version':
        r['client'].patch(BASE+'/profile', json={'timezone': 'UTC'})
    else:
        r['snapshot']['projects'][0]['status'] = 'COMPLETED'
    assert submit(r, assessment_body(r, order)).status_code in (403, 409)
    assert r['store'].list('coordinator_messages') == []


@pytest.mark.parametrize('gate', ['NOT_DUE', 'NO_CHANGE', 'OBSERVE'])
def test_closed_gate_cannot_be_claimed_or_invoke_model(routine, gate):
    r = routine; r['store'].update('coordinator_triggers', r['trigger']['trigger_id'], {'gate': gate, 'semantic_status': 'NOT_REQUESTED'})
    assert r['client'].post(BASE+'/triggers/claim', json=claim_body(r)).status_code in (403, 409)
    assert r['model_calls'] == []


def test_secret_untrusted_source_and_unknown_action_rejected_without_consuming(routine):
    r = routine; order = claim(r); body = assessment_body(r, order)
    assert submit(r, {**body, 'content': '密码：synthetic-test-only'}).status_code == 422
    assert submit(r, {**body, 'source_refs': [{'type': 'artifact', 'artifact_id': 'not-authorized'}]}).status_code == 422
    assert submit(r, {**body, 'outcome': 'PROJECT'}).status_code == 422
    assert submit(r, {**body, 'outcome': 'REPORT', 'content': ''}).status_code == 422
    assert r['store'].list('coordinator_messages') == []
    assert r['store'].get('coordinator_triggers', r['trigger']['trigger_id'])['semantic_status'] == 'CLAIMED'


def test_responded_message_trigger_is_not_left_for_routine_consumer(routine):
    r = routine; c = r['client']
    response = c.post(BASE+'/messages', json={'session_id': r['session'], 'thread_id': r['thread'], 'content': '简单问答', 'dedupe_key': 'message-once'})
    mid = response.json()['detail']['message_id']
    result = c.post(BASE+'/messages/'+mid+'/respond', json={'session_id': r['session'], 'content': '宿主真正回答', 'dedupe_key': 'reply-once', 'proposal': {'route': 'direct_answer', 'reason': '简单回答'}})
    assert result.status_code == 200
    trigger = next(t for t in r['store'].list('coordinator_triggers') if t['kind'] == 'message')
    assert trigger['semantic_status'] == 'RESPONDED'
    assert trigger['assistant_message_id'] == result.json()['assistant_message_id']
    assert c.post(BASE+'/triggers/claim', json=claim_body(r, trigger_id=trigger['trigger_id'])).status_code == 409


def test_web_cannot_impersonate_host_routine_assessor(routine):
    r = routine
    sid = r['client'].post(BASE+'/sessions', json={'harness': 'web', 'provider_session_id': 'web-browser'}).json()['session_id']
    assert r['client'].post(BASE+'/triggers/claim', json=claim_body(r, session_id=sid)).status_code == 403
