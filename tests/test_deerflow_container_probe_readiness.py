"""Readiness tolerates only the bounded pre-listen failure in all fixed modes."""
from time import monotonic
from types import SimpleNamespace

import pytest

from scripts import master_deerflow_container_probe as probe


@pytest.mark.parametrize("error", ["Docker request failed", "Docker request failed (command failed)"])
def test_startup_connection_failure_can_be_followed_by_verified_readiness(monkeypatch, error):
    document = {"status": "ready", "database": "ok", "checkpointer": "ok"}
    responses = iter([probe.ContainerRuntimeError(error), (200, document)])
    def call(*args, **kwargs):
        value = next(responses)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(probe, "call", call)
    monkeypatch.setattr(probe, "sleep", lambda _: None)
    assert probe.ready(SimpleNamespace(deadline=monotonic() + 2)) == document


@pytest.mark.parametrize("error", ["Docker request failed (output limit)", "Docker request failed (timeout)"])
def test_readiness_does_not_retry_transport_limits(monkeypatch, error):
    calls = []
    def call(*args, **kwargs):
        calls.append(1)
        raise probe.ContainerRuntimeError(error)
    monkeypatch.setattr(probe, "call", call)
    with pytest.raises(probe.ContainerRuntimeError) as raised:
        probe.ready(SimpleNamespace(deadline=monotonic() + 2))
    assert str(raised.value) == error and calls == [1]
