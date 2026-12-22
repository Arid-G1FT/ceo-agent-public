"""Text Broker probe guardrails without model, Docker or real ledger access."""

import json
import os

import pytest

from adapters.executors.kimi_code import provider
from packages.contracts.deerflow_context import canonical, digest
from packages.contracts.deerflow_inference import build_inference_request
from tests.test_deerflow_provider_broker import PROVIDER_USAGE, completion
from test_deerflow_restore_probe_failure_cleanup import kernel, release
from test_deerflow_worker import bridge, message


MARKER = "DF_SAMPLE_570392846127"
APPROVED_BODY = build_inference_request(f"Return only {MARKER}.")
RUN = {"status": "success", "llm_call_count": 1, "total_input_tokens": 10,
       "total_output_tokens": 2, "total_tokens": 12}


@pytest.fixture
def probe():
    from scripts import master_deerflow_container_broker_probe
    return master_deerflow_container_broker_probe


@pytest.fixture
def project_books(tmp_path, monkeypatch):
    project = tmp_path / "synthetic-project-root"
    data = project / "data"
    data.mkdir(parents=True)
    names = ("real-usage-ledger.json", "real-parallel-usage-ledger.json")
    raw = b'{"request_count":2,"total_tokens":20,"reserved_tokens":0,"cash_cost_cny":0,"records":[]}'
    for name in names:
        (data / name).write_bytes(raw)
    monkeypatch.setattr(provider, "ROOT", project)
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(data / names[0]))
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "6")
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "3000")
    return project, data, names, raw


def test_synthetic_scope_never_uses_inherited_project_books(probe, project_books, tmp_path):
    original_root, original_data, names, raw = project_books
    verdict_dir = tmp_path / "isolated-probe"
    verdict_dir.mkdir()
    with probe.ledger_scope(verdict_dir, live=False):
        assert provider.ROOT != original_root and provider.ROOT.is_relative_to(verdict_dir)
        assert provider.ledger_path() == provider.ROOT / "data" / names[0]
        history = provider.ledger_path().with_name(names[1])
        assert history.is_file() and provider.load_ledger()["reserved_tokens"] == 0
        assert all((original_data / name).read_bytes() == raw for name in names)
    assert provider.ROOT == original_root and provider.ledger_path() == original_data / names[0]
    assert (os.environ["CEO_AGENT_MAX_REQUESTS"], os.environ["CEO_AGENT_MAX_TOKENS"]) == ("6", "3000")


def test_synthetic_scope_refuses_the_actual_accounting_directory(probe, project_books):
    original_root, data, names, raw = project_books
    with pytest.raises(ValueError):
        with probe.ledger_scope(data, live=False):
            pytest.fail("A synthetic run accepted the project's real accounting directory")
    assert provider.ROOT == original_root and set(item.name for item in data.iterdir()) == set(names)
    assert all((data / name).read_bytes() == raw for name in names)


def test_live_scope_refuses_a_redirected_project_ledger(probe, project_books, tmp_path, monkeypatch):
    original_root, data, names, raw = project_books
    verdict_dir = tmp_path / "isolated-probe"
    verdict_dir.mkdir()
    wrong = verdict_dir / "local-book.json"
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(wrong))
    with pytest.raises(ValueError):
        with probe.ledger_scope(verdict_dir, live=True):
            pytest.fail("Live mode accepted a redirected accounting path")
    assert not wrong.exists() and provider.ROOT == original_root
    assert all((data / name).read_bytes() == raw for name in names)


def test_one_turn_sender_limits_attempts_before_forwarding_and_survives_errors(probe):
    calls = []

    def sender(body, *, deadline):
        calls.append((body, deadline))
        raise TimeoutError("synthetic unknown outcome")

    gated = probe.OneTurnSender(sender, APPROVED_BODY)
    with pytest.raises((ValueError, RuntimeError)):
        gated(b"{}", deadline=10)
    assert not calls and gated.calls == 0
    with pytest.raises(TimeoutError):
        gated(APPROVED_BODY, deadline=10)
    with pytest.raises(RuntimeError):
        gated(APPROVED_BODY, deadline=10)
    assert gated.calls == 1 and calls == [(APPROVED_BODY, 10)]


def test_delivery_evidence_binds_native_response_to_exact_text_and_usage(probe):
    body = completion(text=MARKER)
    evidence = probe.verify_delivery(RUN, body, MARKER)
    assert evidence == {"response_sha256": digest(body.decode("utf-8")), "text_sha256": digest(MARKER),
                        "usage": PROVIDER_USAGE}
    assert MARKER not in canonical(evidence)


@pytest.mark.parametrize("drift", ["marker", "missing_usage", "counter", "two_calls", "native_error"])
def test_wrong_delivery_never_produces_acceptance_evidence(probe, drift):
    run, body = RUN.copy(), completion(text=MARKER)
    if drift == "marker":
        body = completion(text=MARKER + " uncertain")
    elif drift == "missing_usage":
        body = completion(text=MARKER, usage=None)
    elif drift == "counter":
        body = completion(text=MARKER, usage={"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13})
    elif drift == "two_calls":
        run["llm_call_count"] = 2
    else:
        run["status"] = "error"
    with pytest.raises(ValueError):
        probe.verify_delivery(run, body, MARKER)


def test_live_gate_requires_a_passed_synthetic_receipt_for_the_same_release(probe, tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "EVIDENCE", tmp_path)
    directory = tmp_path / "synthetic"
    directory.mkdir()
    path = directory / "summary.json"
    release = "a" * 64
    verdict = {"status": "PASSED", "mode": "synthetic", "image_id": probe.IMAGE_ID,
               "release_metadata_sha256": release, "sender_calls": 1, "external_provider_requests": 0,
               "independent_absence": "FULL_ID_VERIFIED", "post_removal_replay": "IDENTICAL_WITHOUT_GATEWAY",
               "kernel_cleanup": {"kernel_lease": "CLOSED"}}
    path.write_text(json.dumps(verdict), encoding="utf-8")
    probe.require_synthetic_pass(path, release)
    for change in ({"status": "FAILED"}, {"release_metadata_sha256": "b" * 64},
                   {"mode": "live"}, {"external_provider_requests": 1}, {"kernel_cleanup": {}},
                   {"error": {"phase": "context-exit", "type": "RuntimeError"}}):
        path.write_text(json.dumps(verdict | change), encoding="utf-8")
        with pytest.raises(ValueError):
            probe.require_synthetic_pass(path, release)


def test_broker_prepared_and_renewed_failure_revokes_only_its_owned_authority(
        probe, kernel, release, tmp_path, monkeypatch):
    from time import monotonic
    from packages.contracts.deerflow_inference import inference_policy_sha256
    from services.control_plane.store import Store

    def fail_after_heartbeat(*args):
        attempt, = Store().list("attempts")
        order = Store().get("host_work_orders", attempt["attempt_id"])["order"]
        fence = {key: order[key] for key in ("identity", "lease_id", "fencing_token")}
        response = kernel.post(f"/api/v2/host/attempts/{attempt['attempt_id']}/heartbeat",
                               json={**fence, "source_ref": "synthetic-broker-test", "lease_seconds": 60})
        assert response.status_code == 200
        raise RuntimeError("synthetic pre-container failure")

    monkeypatch.setattr(probe, "_image_profile", fail_after_heartbeat)
    summary = {"status": "FAILED", "mode": "synthetic", "cleanup": {}}
    probe.exercise(kernel, tmp_path, {**release, "egress_policy_sha256": inference_policy_sha256()},
                   probe._fixture_sender, monotonic() + 60, summary)
    assert summary["error"] == {"phase": "register-and-arm", "type": "RuntimeError"}
    assert "authority_revocation_error" not in summary
    authority = summary["failure_authority_revocation"]
    assert authority["attempt_status"] == "CANCELLED" and authority["lease_expires_at"] is None
    assert len(authority["grant_status"]) == 1 and set(authority["grant_status"].values()) == {"REVOKED"}


def test_saved_marker_receipt_replays_without_gateway_access(probe, bridge):
    from uuid import uuid4
    from services.control_plane.store import Store
    worker, gateway, order, grant, _ = bridge
    grant()
    worker.start(order)
    gateway.status = "success"
    gateway.messages = [message(order, gateway, 2, probe.MARKER)]
    result = worker.submit_receipt(order, gateway.run_id, expected_marker=probe.MARKER)
    # Synthetic persisted cleanup state makes the real Kernel use its saved-result route.
    Store().update("attempts", order.attempt_id, {"execution_lease_closed": True, "lease_expires_at": None,
        "deerflow_container": {"instance_id": str(uuid4()), "container_id": "d" * 64, "state": "CLOSED",
                               "lifecycle_receipt": {"kernel_lease": "CLOSED", "run_id": gateway.run_id}}})
    assert probe._replay_saved_result(worker, order, gateway.run_id, result) == result
    assert len(Store().list("host_results")) == 1


def test_new_worker_recovers_the_original_run_and_cursor_without_dispatch(probe, bridge, monkeypatch):
    from tests.test_deerflow_worker import execution_events, journal_row
    from services.control_plane.store import Store
    worker, gateway, order, grant, _ = bridge
    monkeypatch.setattr(probe, "MODEL", worker.model_name)
    grant()
    worker.start(order)
    gateway.journal = [journal_row(order, gateway, 1, "run.start", "synthetic")]
    calls = gateway.calls.copy()
    fresh, recovered, proof = probe._recover_live_worker(worker.kernel, gateway, order, gateway.run_id, claim_key="fixture")
    assert fresh is not worker and fresh.gateway is gateway
    assert recovered.attempt_id == order.attempt_id
    assert proof["run_id"] == gateway.run_id and proof["cursor_after"] == 1
    assert proof["cursor_before"] == 0 and proof["new_dispatch_authorizations"] == 0
    assert len(execution_events(order)) == 1 and calls == gateway.calls
    assert len(Store().list("attempts")) == 1


def test_synthetic_credential_is_scoped_used_once_and_never_added_to_body(probe, monkeypatch):
    import os
    from time import monotonic

    key = "CEO_AGENT_L2_SYNTHETIC_CREDENTIAL"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "existing-test-value")
    calls = []
    monkeypatch.setattr(probe, "_fixture_sender", lambda body, **kwargs: calls.append(body) or object())
    with probe._synthetic_credential() as (canary, sender):
        assert os.environ[key].encode() == canary
        assert os.environ["DEEPSEEK_API_KEY"] == "existing-test-value"
        sender(b"approved body", deadline=monotonic() + 5)
        assert sender.canary_uses == 1 and calls == [b"approved body"]
        with pytest.raises(ValueError):
            sender(canary, deadline=monotonic() + 5)
        assert calls == [b"approved body"]
    assert key not in os.environ and os.environ["DEEPSEEK_API_KEY"] == "existing-test-value"


@pytest.mark.parametrize("changed", [None, "attempt_id", "run_id", "container_id", "missing-check"])
def test_canary_gate_binds_the_same_run_and_complete_receipt(probe, tmp_path, changed):
    from hashlib import sha256

    identity = {"attempt_id": "a", "run_id": "r", "container_id": "c" * 64,
                "release_metadata_sha256": "d" * 64}
    receipt = {**identity, "status": "PASSED", "canary_sha256": "e" * 64,
               "manifest_sha256": "f" * 64, "synthetic_credential_uses": 1,
               "checks": {name: {"checked": 2, "found": False} for name in ("env", "context", "log", "output", "image")}}
    if changed == "missing-check":
        receipt["checks"].pop("log")
    elif changed is not None:
        receipt[changed] = "other-run"
    raw = json.dumps(receipt).encode()
    (tmp_path / "secret-canary.json").write_bytes(raw)
    verdict = {**identity, "secret_canary": receipt, "secret_canary_sha256": sha256(raw).hexdigest()}
    if changed is None:
        assert probe._verified_canary_scope(tmp_path, verdict) == receipt
    else:
        with pytest.raises(ValueError):
            probe._verified_canary_scope(tmp_path, verdict)


def test_success_cannot_survive_kernel_context_exit_failure(probe, project_books, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from pathlib import Path
    import sys
    import sysconfig
    from packages.contracts.deerflow_inference import inference_policy_sha256

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    monkeypatch.setattr(probe, "EVIDENCE", evidence)
    monkeypatch.setattr(probe, "HOST_PYTHON", Path(sys.executable))
    monkeypatch.setattr(probe, "SITE_PACKAGES", Path(sysconfig.get_path("purelib")))
    monkeypatch.setattr(probe, "verified_release", lambda: (
        {"egress_policy_sha256": inference_policy_sha256()}, "a" * 64))

    @contextmanager
    def failing_kernel(_):
        yield object()
        raise RuntimeError("synthetic context exit failure")

    def completed(_kernel, _directory, _release, _sender, _deadline, summary, **kwargs):
        summary["status"] = "PASSED"

    monkeypatch.setattr(probe, "kernel_api", failing_kernel)
    monkeypatch.setattr(probe, "exercise", completed)
    assert probe.run_probe("exit-failure") == 1
    assert json.loads((evidence / "exit-failure/summary.json").read_text("utf-8"))["status"] == "FAILED"
