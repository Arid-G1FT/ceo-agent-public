import json
import pytest

from adapters.executors.kimi_code import provider


@pytest.fixture(autouse=True)
def isolation(tmp_path, monkeypatch):
    monkeypatch.setenv('CEO_AGENT_LEDGER', str(tmp_path / 'ledger.json'))
    monkeypatch.setenv('CEO_AGENT_PROVIDER_OUTPUT', str(tmp_path / 'diagnostics'))
    def forbidden(*args, **kwargs):
        kwargs.clear()
        pytest.fail('No real process allowed', pytrace=False)
    monkeypatch.setattr(provider.subprocess, 'Popen', forbidden)


def test_web_budget_rejected_before_process_or_request_when_capacity_insufficient(monkeypatch):
    monkeypatch.setenv('CEO_AGENT_MAX_TOKENS', '1500')
    with pytest.raises(provider.ProviderError, match='token budget'):
        provider.run_kimi('中' * 1000, 'web-budget', 'web-coordinator')
    assert provider.load_ledger()['request_count'] == 0


@pytest.mark.parametrize('value', [
    '{"api_key":"synthetic-secret-value"}',
    '密码：synthetic-secret-value',
    json.dumps({'payload': {'password': 'synthetic-secret-value'}}, ensure_ascii=True),
    json.dumps({'content': json.dumps({'密钥': 'synthetic-secret-value'}, ensure_ascii=True)}),
    '-----BEGIN PRIVATE KEY-----\nsynthetic-secret-value\n-----END PRIVATE KEY-----',
])
def test_diagnostic_never_persists_structured_or_encoded_credentials(value):
    diagnostic = provider.save_diagnostic('diagnostic', value, '', 1).read_text(encoding='utf-8')
    assert 'synthetic-secret-value' not in diagnostic
    assert 'raw_sha256' in diagnostic


def test_strict_web_reservation_accounts_for_input_and_output_without_estimating_usage(monkeypatch):
    class Process:
        returncode = 0
        def __init__(self, command, **kwargs):
            kwargs.clear()
            ledger = provider.load_ledger()
            assert ledger['reserved_tokens'] >= len('prompt'.encode()) + 1024
            self.command = command
        def communicate(self, timeout=None):
            return '\n'.join([json.dumps({'session_id': 'own-new-session', 'role': 'assistant', 'content': '{"content":"reply"}'}),
                              json.dumps({'type': 'usage.record', 'usage': {'inputOther': 20, 'output': 4, 'inputCacheRead': 0, 'inputCacheCreation': 0}})]), ''
    monkeypatch.setattr(provider.subprocess, 'Popen', Process)
    receipt = provider.run_kimi('prompt', 'web-safety', 'web-coordinator')
    ledger = provider.load_ledger()
    assert receipt['usage']['total_tokens'] == ledger['total_tokens'] == 24
    assert ledger['reserved_tokens'] == 0
