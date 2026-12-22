from concurrent.futures import ThreadPoolExecutor

from packages.contracts.schemas import now
from services.coordinator.api import run_due_triggers
from tests.v2_personal.test_personal import env, memory, message, respond, session, thread


def test_message_is_a_deduped_unified_trigger(env):
    make, _, store = env; c = make(); sid = session(c); tid = thread(c, sid)
    message(c, sid, tid); message(c, sid, tid)
    triggers = store.list('coordinator_triggers')
    assert len(triggers) == 1
    assert triggers[0]['kind'] == 'message'
    assert triggers[0]['gate'] == 'PASS'
    assert triggers[0]['notify'] is False


def test_concurrent_duplicate_message_calls_model_once(env):
    make, _, _ = env; calls = []
    def model(context):
        calls.append(context)
        return {'content': '真实测试模型返回', 'proposal': {'route': 'direct_answer', 'reason': '回答'}}
    c = make(model); sid = session(c, 'web'); tid = thread(c, sid)
    body = {'session_id': sid, 'thread_id': tid, 'content': '同时重试', 'dedupe_key': 'parallel'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: c.post('/api/v2/coordinator/messages', json=body), range(2)))
    assert [r.status_code for r in results] == [200, 200]
    assert results[0].json() == results[1].json()
    assert len(calls) == 1


def test_due_schedule_restores_idempotently_and_stays_silent(env):
    make, kernel, store = env; calls = []
    c = make(); sid = session(c); tid = thread(c, sid)
    c.patch('/api/v2/coordinator/profile', json={'proactive_mode': 'assist'})
    response = respond(c, sid, message(c, sid, tid), 'schedule', {'title': '检查进展', 'due_at': now().isoformat()})
    assert response.status_code == 200
    first = run_due_triggers(kernel, lambda context: calls.append(context))
    second = run_due_triggers(kernel, lambda context: calls.append(context))
    assert first == second
    assert first['items'][0]['gate'] == 'PASS'
    assert first['items'][0]['notify'] is False
    schedule = store.list('coordinator_schedules')[0]
    assert c.patch('/api/v2/coordinator/schedules/'+schedule['schedule_id'], json={'status': 'PAUSED'}).status_code == 200
    assert run_due_triggers(kernel)['items'] == []
    assert calls == [] and kernel.project_count == 0


def test_provider_context_filters_unauthorized_and_rejected_secrets(env):
    make, _, store = env; contexts = []
    store.insert('coordinator_memories', {'owner_id': 'outside-owner', 'normalized_key': 'outside', 'statement': 'forbidden-context', 'status': 'ACTIVE', 'sensitivity': 'public'})
    def model(context):
        contexts.append(context)
        return {'content': 'token=synthetic-refused', 'proposal': {'route': 'direct_answer', 'reason': 'reply'}}
    c = make(model); memory(c, '我的授权偏好')
    sid = session(c, 'web'); tid = thread(c, sid)
    result = c.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': '测试安全上下文', 'dedupe_key': 'safe'})
    assert result.status_code == 422
    assert [m['statement'] for m in contexts[0]['memories']] == ['我的授权偏好']
    assert all('token=' not in m['content'] for m in store.list('coordinator_messages'))


def test_model_failure_preserves_user_message_without_fabricating_reply(env):
    make, _, store = env
    def broken_model(context):
        raise RuntimeError('synthetic internal failure')
    c = make(broken_model); sid = session(c, 'web'); tid = thread(c, sid)
    result = c.post('/api/v2/coordinator/messages', json={'session_id': sid, 'thread_id': tid, 'content': '保留用户输入', 'dedupe_key': 'failed'})
    assert result.status_code == 502
    assert result.json()['detail']['message_id']
    assert 'synthetic internal failure' not in result.text
    assert [m['role'] for m in store.list('coordinator_messages')] == ['user']


def test_foreign_session_thread_and_response_denied(env):
    make, _, store = env; c = make()
    store.insert('coordinator_sessions', {'session_id': 'outside', 'owner_id': 'other', 'harness': 'codex', 'provider_session_id': 'other'})
    assert c.get('/api/v2/coordinator/threads?session_id=outside').status_code == 404
    assert c.post('/api/v2/coordinator/threads', json={'session_id': 'outside', 'title': '不可读'}).status_code == 404


def test_memory_correction_preserves_old_source_and_user_priority(env):
    make, _, store = env; c = make(); original = memory(c).json()
    corrected = c.post('/api/v2/coordinator/memories/'+original['memory_id']+'/correct', json={'statement': '始终简体中文', 'expected_version': 1, 'source_refs': [{'ref': 'explicit-correction'}]}).json()
    assert store.get('coordinator_memories', original['memory_id'])['status'] == 'SUPERSEDED'
    assert store.get('coordinator_memories', original['memory_id'])['source_refs'] == original['source_refs']
    assert memory(c, '模型猜测用英语', origin='model').status_code == 409
    assert c.get('/api/v2/coordinator/memories').json()['items'][0]['memory_id'] == corrected['memory_id']
