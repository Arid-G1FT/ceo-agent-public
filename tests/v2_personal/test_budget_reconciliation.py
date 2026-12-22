"""Budget safety contracts: in-memory ledger and mocked CLI, never real calls."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.executors.kimi_code import provider


@pytest.fixture
def budget(monkeypatch):
    state = {'ledger': {
        'schema_version': 'ceo-agent-real-usage/v1', 'request_count': 0,
        'total_tokens': 0, 'reserved_tokens': 0, 'cash_cost_cny': 0, 'records': [],
    }}
    monkeypatch.setattr(provider, 'load_ledger', lambda: deepcopy(state['ledger']))
    monkeypatch.setattr(provider, 'save_ledger', lambda ledger: state.update(ledger=deepcopy(ledger)))
    # Replace only the provider's os reference; do not inspect user credentials.
    monkeypatch.setattr(provider, 'os', SimpleNamespace(name='nt', environ={
        'CEO_AGENT_MAX_REQUESTS': '60', 'CEO_AGENT_MAX_TOKENS': '100000',
    }))
    monkeypatch.setattr(provider, '_CANCELLED', set())
    monkeypatch.setattr(provider, '_PROCESSES', {})
    monkeypatch.setattr(provider, 'session_usage', lambda _: ({}, 'UNVERIFIED'))
    monkeypatch.setattr(provider, 'save_diagnostic', lambda *args, **kwargs: Path('mock-only-diagnostic.json'))
    monkeypatch.setattr(provider, 'stop_process', lambda process: setattr(process, 'returncode', -15))
    monkeypatch.setattr(provider.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('unmocked process launch forbidden'))
    return state, monkeypatch


def assert_pending(state):
    ledger = state['ledger']
    assert ledger['request_count'] == 1
    assert ledger['total_tokens'] == 0
    record = ledger['records'][0]
    assert record['reconciliation_status'] == 'PENDING'
    assert record['tokens'] is None
    assert ledger['reserved_tokens'] == record['reserved_tokens'] > 0
    with pytest.raises(provider.ProviderError):
        provider.reserve('must-not-start-another-request', 'test', required_tokens=1)
    assert state['ledger']['request_count'] == 1


def test_started_unknown_usage_keeps_reservation_and_blocks_new_request(budget):
    state, _ = budget
    receipt_id, reserved = provider.reserve('unknown-started', 'test', required_tokens=1000)
    result = provider.settle(receipt_id, reserved, status='FAILED', process_started=True,
                             tokens=0, usage_status='UNVERIFIED')
    assert isinstance(result, dict)
    assert_pending(state)


def test_started_missing_usage_never_defaults_to_zero(budget):
    state, _ = budget
    receipt_id, reserved = provider.reserve('missing-started', 'test', required_tokens=1000)
    provider.settle(receipt_id, reserved, status='FAILED', process_started=True)
    assert_pending(state)


class MockProcess:
    def __init__(self, stdout='', returncode=0, timeout=False):
        self.stdout, self.returncode, self.timeout = stdout, returncode, timeout
        self.calls = 0

    def communicate(self, timeout=None):
        self.calls += 1
        if self.timeout and self.calls == 1:
            raise provider.subprocess.TimeoutExpired('mock-cli', timeout)
        return self.stdout, 'mock process diagnostic'


def output(usage=None, with_session=True):
    lines = [json.dumps({'role': 'assistant', 'content': 'mock generated response',
                         **({'session_id': 'session-created-by-test'} if with_session else {})})]
    if usage is not None:
        lines.append(json.dumps({'type': 'usage.record', 'usage': usage}))
    return '\n'.join(lines)


def run_without_requiring_business_success(attempt_id):
    try:
        provider.run_kimi('A bounded non-secret writing request.', attempt_id, 'web-coordinator')
    except provider.ProviderError:
        pass


@pytest.mark.parametrize('usage', [
    {'output': 7},
    {'inputOther': 10, 'output': 7},
    {'total_tokens': 17},
    {'inputOther': -1, 'inputCacheRead': 0, 'inputCacheCreation': 0, 'output': 7},
    {'inputOther': True, 'inputCacheRead': 0, 'inputCacheCreation': 0, 'output': 7},
    {'inputOther': '10', 'inputCacheRead': 0, 'inputCacheCreation': 0, 'output': 7},
])
def test_partial_or_invalid_stream_usage_cannot_release_budget(budget, usage):
    state, monkeypatch = budget
    monkeypatch.setattr(provider.subprocess, 'Popen', lambda *args, **kwargs: MockProcess(output(usage)))
    run_without_requiring_business_success('invalid-usage')
    assert_pending(state)


@pytest.mark.parametrize('returncode,with_session', [(0, True), (0, False), (1, True)])
def test_exit_without_current_usage_retains_pending_budget(budget, returncode, with_session):
    state, monkeypatch = budget
    monkeypatch.setattr(provider.subprocess, 'Popen', lambda *args, **kwargs: MockProcess(output(with_session=with_session), returncode))
    run_without_requiring_business_success('no-usage-on-exit')
    assert_pending(state)


def test_timeout_after_launch_does_not_refund_unknown_consumption(budget):
    state, monkeypatch = budget
    process = MockProcess(output(), timeout=True)
    monkeypatch.setattr(provider.subprocess, 'Popen', lambda *args, **kwargs: process)
    with pytest.raises(provider.ProviderError):
        provider.run_kimi('A bounded writing request.', 'timeout-started', 'web-coordinator')
    assert process.calls == 2
    assert_pending(state)


def test_cancel_after_launch_does_not_refund_unknown_consumption(budget):
    state, monkeypatch = budget
    def cancelled_launch(*args, **kwargs):
        provider._CANCELLED.add('cancelled-after-launch')
        return MockProcess(output())
    monkeypatch.setattr(provider.subprocess, 'Popen', cancelled_launch)
    with pytest.raises(provider.ProviderError):
        provider.run_kimi('A bounded writing request.', 'cancelled-after-launch', 'web-coordinator')
    assert_pending(state)


def test_proven_process_start_failure_can_release_zero_consumption(budget):
    state, monkeypatch = budget
    def failed_launch(*args, **kwargs):
        raise OSError('mock process was never created')
    monkeypatch.setattr(provider.subprocess, 'Popen', failed_launch)
    with pytest.raises(provider.ProviderError):
        provider.run_kimi('A bounded writing request.', 'never-started', 'web-coordinator')
    ledger = state['ledger']
    assert ledger['request_count'] == 1
    assert ledger['reserved_tokens'] == 0 and ledger['total_tokens'] == 0
    assert ledger['records'][0]['tokens'] == 0
    assert ledger['records'][0].get('reconciliation_status') != 'PENDING'
    provider.reserve('allowed-after-proven-start-failure', 'test', required_tokens=1)


def test_explicit_prelaunch_failure_can_settle_zero(budget):
    state, _ = budget
    receipt_id, reserved = provider.reserve('not-launched', 'test', required_tokens=1000)
    result = provider.settle(receipt_id, reserved, status='FAILED', process_started=False)
    assert isinstance(result, dict)
    assert result['tokens'] == 0
    assert state['ledger']['reserved_tokens'] == 0
    assert state['ledger']['total_tokens'] == 0


def test_late_verified_reconciliation_is_idempotent_and_preserves_request_count(budget):
    state, _ = budget
    receipt_id, reserved = provider.reserve('late-accounting', 'test', required_tokens=1000)
    provider.settle(receipt_id, reserved, status='FAILED', process_started=True, usage_status='UNVERIFIED')
    assert_pending(state)
    first = provider.settle(receipt_id, reserved, status='SETTLED', process_started=True,
                            tokens=37, usage_status='AUDITED')
    second = provider.settle(receipt_id, reserved, status='SETTLED', process_started=True,
                             tokens=37, usage_status='AUDITED')
    assert first == second
    ledger = state['ledger']
    assert ledger['request_count'] == 1 and len(ledger['records']) == 1
    assert ledger['total_tokens'] == 37 and ledger['reserved_tokens'] == 0
    assert ledger['records'][0]['reconciliation_status'] != 'PENDING'
    with pytest.raises(provider.ProviderError):
        provider.settle(receipt_id, reserved, status='SETTLED', process_started=True,
                        tokens=38, usage_status='AUDITED')
    assert state['ledger']['total_tokens'] == 37
    assert state['ledger']['reserved_tokens'] == 0


def test_explicit_verified_total_without_usage_status_remains_compatible(budget):
    state, _ = budget
    receipt_id, reserved = provider.reserve('legacy-explicit-total', 'test', required_tokens=1000)
    result = provider.settle(receipt_id, reserved, status='SETTLED', tokens=77, usage={'output': 77})
    assert result['tokens'] == 77
    assert state['ledger']['total_tokens'] == 77
    assert state['ledger']['reserved_tokens'] == 0
