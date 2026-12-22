"""Replacement watchdog reuses the original ledger; no real Docker calls."""

import shutil
from types import SimpleNamespace

import pytest

from adapters.executors.deerflow import container_watchdog as watch
from adapters.executors.deerflow.container_runtime import ContainerRuntimeError
from test_deerflow_container_generation import generations, profile, inspection, persist_watchdog, TARGET_ID
from test_deerflow_container_watchdog import observe


def test_checkpoint_replaced_is_a_distinct_verified_retirement_reason(tmp_path, monkeypatch):
    _, _, receipt = observe(tmp_path, monkeypatch, request={"container_id": "a" * 64, "reason": "checkpoint_replaced"})
    assert receipt["reason"] == "checkpoint_replaced"
    assert receipt["status"] == "VERIFIED" and receipt["container_absent"]


def test_replacement_watchdog_entry_reopens_shared_custom_budget(generations, tmp_path, monkeypatch):
    source = generations.source
    target = source.for_replacement(generations.target, generations.sealed)
    target.create()
    spec = persist_watchdog(target, TARGET_ID)
    project = tmp_path / "project"
    owned = project / "evidence/v2/kernel/attempt"
    owned.parent.mkdir(parents=True)
    shutil.copytree(source.directory, owned)
    monkeypatch.setattr(watch, "ROOT", project)
    monkeypatch.setattr(watch, "ProcessHandle", lambda *args: SimpleNamespace(alive=lambda: True, close=lambda: None))
    seen = []
    def monitor(runtime, container_id, alive, **kwargs):
        seen.append(runtime)
        assert container_id == TARGET_ID and alive()
        return {"status": "VERIFIED"}
    monkeypatch.setattr(watch, "monitor", monitor)
    assert watch.run(owned / "replacement") == {"status": "VERIFIED"}
    runtime = seen[0]
    assert runtime.cli.directory == owned / "docker-cli"
    assert runtime.cli.per_call_output_limit == source.cli.per_call_output_limit
    assert runtime.cli.total_output_limit == source.cli.total_output_limit
    assert runtime.cli.timeout == 5 and runtime.deadline <= spec["deadline_monotonic"]
    assert not (owned / "replacement/docker-cli").exists()


def test_replacement_refuses_create_if_original_cleanup_capacity_is_not_reserved(generations):
    source = generations.source
    # Leave less than the six full calls required for cleanup and an independent absence check.
    for _ in range(3):
        source.cli._reserve(True, 0)
    before = list(generations.calls)
    with pytest.raises(ContainerRuntimeError, match="cleanup"):
        source.for_replacement(generations.target, generations.sealed)
    assert not (source.directory / "replacement").exists()
    assert generations.calls == before
