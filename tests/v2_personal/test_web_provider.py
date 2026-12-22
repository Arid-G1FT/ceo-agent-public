import json
from unittest.mock import Mock

import pytest

from adapters.executors.kimi_code import provider
from packages.contracts.v2 import ResponseInput
from services.coordinator.web_provider import configured_model


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.delenv('CEO_AGENT_WEB_PROVIDER', raising=False)
    monkeypatch.delenv('CEO_AGENT_WEB_KIMI_ENABLED', raising=False)
    fake = Mock(return_value={
        'receipt_id': 'receipt-owned-by-call', 'session_id': 'session-created-by-call',
        'provider': 'kimi', 'simulated_only': False,
        'raw_output': json.dumps({'content': '这是实际模型回执内容。', 'proposal': {'route': 'direct_answer', 'reason': '简单问题', 'payload': {}}}),
        'usage': {'inputOther': 11, 'inputCacheRead': 3, 'inputCacheCreation': 2, 'output': 5, 'total_tokens': 21},
        'usage_status': 'STREAM_AUDITED',
    })
    monkeypatch.setattr(provider, 'run_kimi', fake)
    monkeypatch.setattr(provider, 'reserve', Mock(side_effect=AssertionError('real budget must never be accessed')))
    monkeypatch.setattr(provider.subprocess, 'Popen', Mock(side_effect=AssertionError('real process must never start')))
    return monkeypatch, fake


def enable(setup):
    monkeypatch, fake = setup
    monkeypatch.setenv('CEO_AGENT_WEB_PROVIDER', 'kimi')
    monkeypatch.setenv('CEO_AGENT_WEB_KIMI_ENABLED', '1')
    return configured_model(), fake


def context():
    return {'coordinator_id': 'chief-of-staff', 'context_policy': 'necessary_authorized_snapshot_only',
            'profile': {'owner_id': 'local-user', 'timezone': 'Asia/Shanghai', 'proactive_mode': 'observe', 'preferences': {'language': '中文'}},
            'messages': [{'message_id': 'message-source', 'thread_id': 'thread-not-needed', 'source_session_id': 'host-not-needed', 'role': 'user', 'content': '回答一个简单问题', 'response': {'metadata': 'not-needed-in-prompt'}}],
            'memories': [{'memory_id': 'memory-source', 'owner_id': 'local-user', 'normalized_key': 'language', 'statement': '用户明确要求中文', 'origin': 'user_correction', 'version': 2, 'status': 'ACTIVE', 'source_refs': [{'type': 'user_input', 'ref': 'explicit'}]}]}


@pytest.mark.parametrize('name,flag', [('', ''), ('kimi', ''), ('kimi', '0'), ('', '1')])
def test_provider_requires_both_explicit_switches(setup, name, flag):
    monkeypatch, fake = setup
    monkeypatch.setenv('CEO_AGENT_WEB_PROVIDER', name)
    monkeypatch.setenv('CEO_AGENT_WEB_KIMI_ENABLED', flag)
    assert configured_model() is None
    fake.assert_not_called()


def test_unsupported_provider_is_explicit_configuration_error(setup):
    monkeypatch, fake = setup
    monkeypatch.setenv('CEO_AGENT_WEB_PROVIDER', 'unknown')
    with pytest.raises(RuntimeError, match='configuration'):
        configured_model()
    fake.assert_not_called()


def test_factory_is_lazy_and_reply_uses_only_actual_receipt_usage(setup):
    model, fake = enable(setup)
    assert callable(model)
    fake.assert_not_called()
    result = model(context())
    response = ResponseInput.model_validate({**result, 'session_id': 'web-local', 'dedupe_key': 'response-key'})
    assert response.content == '这是实际模型回执内容。'
    assert response.usage.status == 'OBSERVED'
    assert response.usage.input_tokens == 16 and response.usage.output_tokens == 5
    assert 'receipt-owned-by-call' in response.usage.source_ref
    assert 'session-created-by-call' in response.usage.source_ref
    assert set(result) == {'content', 'proposal', 'usage'}
    assert fake.call_count == 1
    prompt, attempt_id, label = fake.call_args.args
    assert attempt_id.startswith('web-') and label == 'web-coordinator'
    assert 'host-not-needed' not in prompt and 'not-needed-in-prompt' not in prompt
    assert 'thread-not-needed' not in prompt
    assert '用户明确要求中文' in prompt
    assert 'Do not use tools' in prompt
    assert fake.call_args.kwargs.get('session_id') is None


@pytest.mark.parametrize('usage,status', [
    ({'total_tokens': 42}, 'AUDITED'),
    ({'inputOther': 10, 'output': 5}, 'AUDITED'),
    ({'inputOther': 10, 'inputCacheRead': 0, 'inputCacheCreation': 0, 'output': 5}, 'UNVERIFIED'),
    ({'inputOther': -1, 'inputCacheRead': 0, 'inputCacheCreation': 0, 'output': 5}, 'STREAM_AUDITED'),
])
def test_incomplete_unverified_usage_is_unavailable_without_estimates(setup, usage, status):
    model, fake = enable(setup)
    fake.return_value.update(usage=usage, usage_status=status)
    result = model(context())
    assert result['usage']['status'] == 'UNAVAILABLE'
    assert result['usage']['input_tokens'] is None and result['usage']['output_tokens'] is None
    assert 'receipt-owned-by-call' in result['usage']['source_ref']


@pytest.mark.parametrize('bad', [
    'hello without JSON', '[]', '{"content":"回答"}',
    '{"content":"回答","proposal":{"route":"direct_answer","reason":"理由"},"extra":"not-allowed"}',
    '{"content":"回答","proposal":{"route":"unknown","reason":"理由"}}',
    '{"content":"回答","proposal":{"route":"tool_call","reason":"理由","payload":{"tool":"shell"}}}',
])
def test_malformed_or_unsafe_response_has_no_fallback(setup, bad):
    model, fake = enable(setup); fake.return_value['raw_output'] = bad
    with pytest.raises(RuntimeError, match='Web Provider'):
        model(context())
    assert fake.call_count == 1


def test_model_claimed_usage_cannot_override_actual_audit(setup):
    model, fake = enable(setup)
    payload = json.loads(fake.return_value['raw_output'])
    payload['usage'] = {'status': 'OBSERVED', 'input_tokens': 999999, 'output_tokens': 999999, 'source_ref': 'invented'}
    fake.return_value['raw_output'] = json.dumps(payload)
    result = model(context())
    assert result['usage']['input_tokens'] == 16
    assert 'invented' not in result['usage']['source_ref']


@pytest.mark.parametrize('secret', ['密码：synthetic', 'Bearer synthetic', '-----BEGIN PRIVATE KEY-----'])
def test_secret_input_never_reaches_provider(setup, secret):
    model, fake = enable(setup); data = context(); data['messages'][0]['content'] = secret
    with pytest.raises(RuntimeError, match='Web Provider'):
        model(data)
    fake.assert_not_called()


def test_structured_secret_metadata_is_also_rejected(setup):
    model, fake = enable(setup); data = context(); data['profile']['api_key'] = 'synthetic'
    with pytest.raises(RuntimeError):
        model(data)
    fake.assert_not_called()


def test_oversized_or_missing_messages_fail_before_provider(setup):
    model, fake = enable(setup); data = context(); data['messages'][0]['content'] = 'a' * 30000
    with pytest.raises(RuntimeError):
        model(data)
    data['messages'] = []
    with pytest.raises(RuntimeError):
        model(data)
    fake.assert_not_called()


def test_secret_output_never_returns_or_echoes_content(setup):
    model, fake = enable(setup)
    fake.return_value['raw_output'] = json.dumps({'content': '密码：synthetic-output', 'proposal': {'route': 'direct_answer', 'reason': 'answer'}})
    with pytest.raises(RuntimeError) as error:
        model(context())
    assert 'synthetic-output' not in str(error.value)


@pytest.mark.parametrize('field,value', [('receipt_id', ''), ('session_id', ''), ('simulated_only', True)])
def test_non_auditable_or_fake_receipt_is_rejected(setup, field, value):
    model, fake = enable(setup); fake.return_value[field] = value
    with pytest.raises(RuntimeError):
        model(context())


def test_provider_failure_is_sanitized_and_not_retried(setup):
    model, fake = enable(setup)
    fake.side_effect = provider.ProviderError('password=synthetic-process-error')
    with pytest.raises(RuntimeError) as error:
        model(context())
    assert 'synthetic-process-error' not in str(error.value)
    assert fake.call_count == 1


def test_disabling_switch_also_revokes_previously_configured_callable(setup):
    model, fake = enable(setup); setup[0].setenv('CEO_AGENT_WEB_KIMI_ENABLED', '0')
    with pytest.raises(RuntimeError):
        model(context())
    fake.assert_not_called()
