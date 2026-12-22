from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from scripts import master_deerflow_container_lifecycle_probe as probe
from scripts.master_deerflow_l2_release_probe import IMAGE_ID
from tests.test_deerflow_restore_probe_failure_cleanup import kernel, release


ATTEMPT = "39db1d5d-5b16-4a31-aa42-d41f166426cb"
INSTANCE = "f9e529f1-86d1-4e00-9f53-b818226e45fa"
RUN = "5f01ec2b-4ec6-4bf7-8c99-55de2ab5ff67"
CID = "a" * 64
PROFILE = "b" * 64
FENCE = {"identity": {"agent_id": "fixture-agent"}, "lease_id": "lease", "fencing_token": "seen-before-cancel"}


def identity(**changes):
    return {"attempt_id": ATTEMPT, "instance_id": INSTANCE, "run_id": RUN, "container_id": CID,
            "image_id": IMAGE_ID, "profile_sha256": PROFILE, "deadline_monotonic": 200.0, **changes}


def observed(mode, **changes):
    return {"attempt_id": ATTEMPT, "instance_id": INSTANCE, "container_id": CID, "reason": mode,
            "status": "VERIFIED", "container_absent": True, "absent_by_deadline": True,
            "process_cleanup_status": "CLEANED", "monitor_error_type": None, **changes}


@pytest.mark.parametrize("mode", ("cancel", "deadline", "worker_lost", "gateway_crash"))
def test_cleanup_proof_keeps_the_observed_reason_and_exit(mode):
    crashed = {"id": CID, "status": "exited", "exit_code": 137, "oom_killed": False} if mode == "gateway_crash" else None
    proof = probe.cleanup_proof(mode, identity(), observed(mode), independently_absent=True,
                                watchdog_exit_code=0, exit_receipt=crashed)
    assert proof == {"instance_id": INSTANCE, "container_id": CID, "reason": mode, "container_absent": True,
                     "observed_image_id": IMAGE_ID, "observed_profile_sha256": PROFILE,
                     "container_exit_code": 137 if crashed else None}


@pytest.mark.parametrize("field, value", [("reason", "cancel"), ("attempt_id", INSTANCE), ("instance_id", ATTEMPT),
                                         ("container_id", "b" * 64), ("absent_by_deadline", False)])
def test_cleanup_proof_requires_same_watchdog_observation(field, value):
    with pytest.raises(ValueError):
        probe.cleanup_proof("deadline", identity(), observed("deadline", **{field: value}),
                            independently_absent=True, watchdog_exit_code=0)


@pytest.mark.parametrize("container_id, absent, exit_code", [(CID[:12], True, 0), (CID, False, 0), (CID, True, 1)])
def test_cleanup_proof_requires_full_id_independent_absence_and_clean_watchdog(container_id, absent, exit_code):
    with pytest.raises(ValueError):
        probe.cleanup_proof("worker_lost", identity(container_id=container_id),
                            observed("worker_lost", container_id=container_id), independently_absent=absent,
                            watchdog_exit_code=exit_code)


@pytest.mark.parametrize("crashed", [None, {"id": CID, "status": "running", "exit_code": 137, "oom_killed": False},
                                    {"id": CID, "status": "exited", "exit_code": 0, "oom_killed": False},
                                    {"id": CID, "status": "exited", "exit_code": 137, "oom_killed": True},
                                    {"id": "c" * 64, "status": "exited", "exit_code": 137, "oom_killed": False}])
def test_gateway_crash_requires_observed_non_oom_exit_of_the_owned_container(crashed):
    with pytest.raises(ValueError):
        probe.cleanup_proof("gateway_crash", identity(), observed("gateway_crash"), independently_absent=True,
                            watchdog_exit_code=0, exit_receipt=crashed)


def test_running_evidence_binds_native_status_mailbox_and_durable_run():
    from adapters.executors.deerflow.container_broker import make_request

    input_hash = "c" * 64
    run = {"thread_id": ATTEMPT, "run_id": RUN, "status": "running"}
    request = make_request(RUN, input_hash)
    state = {"attempt_id": ATTEMPT, "status": "RUNNING", "deerflow_run_id": RUN,
             "deerflow_gateway_status": "running"}
    assert probe.running_evidence(identity(input_sha256=input_hash), run, request, state)["request_id"] == request["request_id"]
    for bad_run, bad_request, bad_state in (
        ({**run, "status": "waiting_for_input"}, request, state),
        (run, None, state),
        (run, make_request(INSTANCE, input_hash), state),
        (run, request, {**state, "deerflow_run_id": INSTANCE}),
    ):
        with pytest.raises(ValueError):
            probe.running_evidence(identity(input_sha256=input_hash), bad_run, bad_request, bad_state)


@pytest.mark.parametrize("late_dispatch, expected_start, expected_cutoff", [(False, 100, 130), (True, 150, 165)])
def test_native_fault_transport_cannot_outlive_its_dispatch_window(
    monkeypatch, tmp_path, late_dispatch, expected_start, expected_cutoff,
):
    from adapters.executors.deerflow import container_runtime, container_threads, container_watchdog, worker
    from adapters.executors.deerflow.container_broker import make_request

    clock = [100.0]
    order = SimpleNamespace(attempt_id=ATTEMPT, model_dump=lambda **kwargs: FENCE)
    generation = SimpleNamespace(container_id=CID, runtime=SimpleNamespace(directory=tmp_path, profile=object(), cli=object()))
    input_hash = "c" * 64
    selected = identity(input_sha256=input_hash, grant_id="grant", deadline_at="1970-01-01T00:03:20+00:00")
    run = {"thread_id": ATTEMPT, "run_id": RUN, "status": "running"}

    class Runtime:
        def __init__(self, profile, directory, cli, *, deadline, deadline_utc=None):
            self.deadline = deadline

        def start(self):
            return CID

        def install(self, document):
            return None

        def pull_provider_request(self, container_id):
            return make_request(RUN, input_hash)

    class Worker:
        def __init__(self, kernel, runtime, model):
            self.runtime = runtime

        def start(self, order):
            assert clock[0] == expected_start
            assert self.runtime.deadline == expected_cutoff
            return run

        def poll(self, order, run_id):
            return run

    monkeypatch.setattr(probe, "monotonic", lambda: clock[0])
    monkeypatch.setattr(probe, "sleep", lambda duration: clock.__setitem__(0, clock[0] + duration))
    monkeypatch.setattr(probe, "ready", lambda runtime: {})
    monkeypatch.setattr(probe, "_wait_for", lambda cut, read, predicate, message: read())
    monkeypatch.setattr(probe, "kernel_json", lambda *args: {
        "state": "RUNNING", "container_id": CID, "deadline_at": selected["deadline_at"],
    })
    monkeypatch.setattr(probe, "_attempt", lambda *args: {
        "attempt_id": ATTEMPT, "status": "RUNNING", "deerflow_run_id": RUN, "deerflow_gateway_status": "running",
    })
    monkeypatch.setattr(container_runtime, "ContainerRuntime", Runtime)
    monkeypatch.setattr(container_threads, "ContainerThreads", lambda runtime: runtime)
    monkeypatch.setattr(container_watchdog, "_read_object", lambda *args: {"deadline_monotonic": 200.0})
    monkeypatch.setattr(worker, "DeerFlowWorker", Worker)
    runtime, _, _ = probe._start_native(object(), order, generation, selected, late_dispatch=late_dispatch)
    assert runtime.deadline == expected_cutoff


@pytest.mark.parametrize("lost", ["fencing_token", "deerflow_terminal_event_seen", "deerflow_event_cursor", "deerflow_cancellation"])
def test_native_cancel_requires_rotated_fence_stop_observation_and_journal(lost):
    run = {"thread_id": ATTEMPT, "run_id": RUN, "status": "interrupted"}
    state = {"attempt_id": ATTEMPT, "status": "CANCELLED", "deerflow_run_id": RUN,
             "deerflow_gateway_status": "interrupted", "deerflow_terminal_event_seen": True,
             "deerflow_event_cursor": 7, "fencing_token": "rotated",
             "deerflow_cancellation": {"run_id": RUN, "gateway_status": "interrupted", "cancel_http": 202}}
    assert probe.cancel_evidence(identity(), run, state, FENCE["fencing_token"], previous_cursor=1)["cancel_http"] == 202
    rejected = {"fencing_token": FENCE["fencing_token"], "deerflow_terminal_event_seen": False,
                "deerflow_event_cursor": 1, "deerflow_cancellation": {"run_id": RUN, "gateway_status": "interrupted"}}
    with pytest.raises(ValueError):
        probe.cancel_evidence(identity(), run, {**state, lost: rejected[lost]}, FENCE["fencing_token"], previous_cursor=1)


def test_deadline_requires_exact_early_rejection_and_replays_only_after_natural_cutoff(monkeypatch):
    sent = []
    now = [100.0]

    def request(method, path, *, json, follow_redirects):
        sent.append((now[0], json.copy()))
        if now[0] < 105.0:
            return SimpleNamespace(status_code=409, json=lambda: {"detail": "container deadline has not elapsed"})
        if len(sent) > 3:
            return SimpleNamespace(status_code=409, json=lambda: {"detail": "conflicting container cleanup proof"})
        return SimpleNamespace(status_code=200, json=lambda: {"reason": "deadline"})

    monkeypatch.setattr(probe, "time", lambda: now[0])
    monkeypatch.setattr(probe, "sleep", lambda duration: now.__setitem__(0, now[0] + duration))
    proof = {"reason": "deadline", "container_exit_code": None}
    closure, timing = probe.submit_cleanup(SimpleNamespace(request=request), "/cleanup", FENCE, proof, cutoff_utc=105)
    assert closure == {"reason": "deadline"}
    assert timing["pre_deadline_http"] == 409
    assert sent[0] == (100, {**FENCE, **proof})
    assert sent[1][0] >= 105
    assert sent[1][1] == sent[2][1] == sent[0][1]
    assert sent[3][1] != sent[2][1]


def test_worker_lost_waits_for_the_actual_lease_before_submitting(monkeypatch):
    sent = []
    now = [100.0]

    def request(method, path, *, json, follow_redirects):
        sent.append(now[0])
        if len(sent) == 3:
            return SimpleNamespace(status_code=409, json=lambda: {"detail": "conflicting container cleanup proof"})
        return SimpleNamespace(status_code=200, json=lambda: {"reason": "worker_lost"})

    monkeypatch.setattr(probe, "time", lambda: now[0])
    monkeypatch.setattr(probe, "sleep", lambda duration: now.__setitem__(0, now[0] + duration))
    probe.submit_cleanup(SimpleNamespace(request=request), "/cleanup", FENCE,
                         {"reason": "worker_lost", "container_exit_code": None}, cutoff_utc=105)
    assert len(sent) == 3 and all(timestamp >= 105 for timestamp in sent)


@pytest.mark.parametrize("field, value", [("worker_pid", 999), ("worker_created", 999), ("container_id", "a" * 12),
                                         ("deadline_monotonic", 200.01), ("deadline_utc", 100.01)])
def test_worker_loss_watchdog_spec_requires_the_child_creation_identity(field, value):
    spec = {"worker_pid": 710, "worker_created": 10001, "container_id": CID, "deadline_utc": 100.0,
            "deadline_monotonic": 200.0,
            "profile": {"attempt_id": ATTEMPT, "instance_id": INSTANCE, "image_id": IMAGE_ID}}
    probe.verify_worker_identity(spec, identity(), worker_pid=710, worker_created=10001, deadline_utc=100)
    with pytest.raises(ValueError):
        probe.verify_worker_identity({**spec, field: value}, identity(), worker_pid=710, worker_created=10001, deadline_utc=100)


def test_worker_loss_config_passes_the_original_monotonic_cutoff(tmp_path, monkeypatch):
    from adapters.executors.deerflow.container_profile import ContainerProfile

    monkeypatch.syspath_prepend(str(probe.ROOT / "scripts"))
    from scripts import master_deerflow_container_watchdog_probe as old_probe

    class StopBeforeLaunch(Exception):
        pass

    def stop(argv):
        raise StopBeforeLaunch

    profile = ContainerProfile(IMAGE_ID, ATTEMPT, INSTANCE)
    runtime = SimpleNamespace(directory=tmp_path, profile=profile, deadline=170.0)
    selected = identity(deadline_at="1970-01-01T00:03:20+00:00", input_sha256="c" * 64, grant_id="grant", cleanup={})
    selected["deadline_monotonic"] = runtime.deadline
    monkeypatch.setattr(old_probe, "_process_created", lambda pid: 1201)
    monkeypatch.setattr(old_probe, "_WorkerCapture", stop)
    with pytest.raises(StopBeforeLaunch):
        probe._exercise_worker_lost({"generation": probe.Generation(runtime)}, selected)
    config = json.loads((tmp_path / "worker-config.json").read_text())
    assert config.get("deadline_monotonic") == 170.0


@pytest.mark.parametrize("rebased_wall_time, expected_cutoff", [(80.0, 170.0), (160.0, 140.0)])
def test_worker_loss_uses_the_earlier_clock_after_a_wall_time_change(tmp_path, monkeypatch, rebased_wall_time, expected_cutoff):
    from adapters.executors.deerflow import container_runtime, container_watchdog

    class StopAtRuntimeCreation(Exception):
        pass

    class Runtime:
        _profile_digest = staticmethod(lambda profile: PROFILE)

        def __init__(self, profile, directory, cli, *, deadline, deadline_utc):
            assert deadline == expected_cutoff
            assert deadline_utc == 200.0
            raise StopAtRuntimeCreation

    config = identity(parent_pid=710, parent_created=1201, deadline_monotonic=170.0,
                      deadline_at="1970-01-01T00:03:20+00:00", profile={
                          "attempt_id": ATTEMPT, "instance_id": INSTANCE, "image_id": IMAGE_ID, "image_env": [],
                      })
    monkeypatch.syspath_prepend(str(probe.ROOT / "scripts"))
    monkeypatch.setattr(probe.os, "getppid", lambda: 710)
    monkeypatch.setattr(probe, "monotonic", lambda: 100.0)
    monkeypatch.setattr(probe, "time", lambda: rebased_wall_time)
    monkeypatch.setattr(container_watchdog, "ProcessHandle", lambda pid, created: SimpleNamespace(alive=lambda: True, close=lambda: None))
    monkeypatch.setattr(container_runtime, "_read_object", lambda *args: config)
    monkeypatch.setattr(container_runtime, "ContainerRuntime", Runtime)
    monkeypatch.setattr(container_runtime.DockerCLI, "reopen", lambda *args, **kwargs: object())
    with pytest.raises(StopAtRuntimeCreation):
        probe._worker(tmp_path)


def test_worker_bootstraps_an_isolated_home_before_the_ledger(tmp_path, monkeypatch):
    from adapters.executors.deerflow import container_runtime, container_watchdog
    from adapters.executors.deerflow.container_profile import ContainerProfile

    class StopAtLedgerInitialization(Exception):
        pass

    @contextmanager
    def ledger(directory):
        assert directory == tmp_path / "worker-ledger"
        home = Path.home()
        assert home == tmp_path / "worker-home" and home.is_dir()
        assert all(probe.os.environ.get(key) == str(home) for key in ("HOME", "USERPROFILE"))
        yield

    def stop_kernel(directory):
        raise StopAtLedgerInitialization

    profile = ContainerProfile(IMAGE_ID, ATTEMPT, INSTANCE)
    config = identity(parent_pid=710, parent_created=1201, deadline_monotonic=probe.monotonic() + 120,
                      deadline_at="2100-01-01T00:00:00+00:00", profile={
                          "attempt_id": ATTEMPT, "instance_id": INSTANCE, "image_id": IMAGE_ID, "image_env": [],
                      }, profile_sha256=container_runtime.ContainerRuntime._profile_digest(profile))
    monkeypatch.syspath_prepend(str(probe.ROOT / "scripts"))
    for key in ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
        monkeypatch.setenv(key, "test-placeholder")
        monkeypatch.delenv(key)
    monkeypatch.setattr(probe.os, "getppid", lambda: 710)
    monkeypatch.setattr(container_watchdog, "ProcessHandle", lambda pid, created: SimpleNamespace(alive=lambda: True, close=lambda: None))
    monkeypatch.setattr(container_runtime, "_read_object", lambda *args: config)
    monkeypatch.setattr(container_runtime.DockerCLI, "reopen", lambda *args, **kwargs: object())
    monkeypatch.setattr(probe, "ledger_scope", ledger)
    monkeypatch.setattr(probe, "kernel_api", stop_kernel)
    with pytest.raises(StopAtLedgerInitialization):
        probe._worker(tmp_path)


def test_ledger_scope_exit_failure_is_saved_as_failed(tmp_path, monkeypatch):
    from packages.contracts.deerflow_inference import inference_policy_sha256

    @contextmanager
    def broken_scope(directory):
        yield
        raise RuntimeError("Ledger scope restoration failed")

    monkeypatch.setattr(sys, "argv", ["probe", "cancel", "ledger-exit-failure"])
    monkeypatch.setattr(probe, "_bootstrap", lambda: None)
    monkeypatch.setattr(probe, "_directory", lambda mode, name: tmp_path / name)
    monkeypatch.setattr(probe, "verified_release", lambda: ({"egress_policy_sha256": inference_policy_sha256()}, "hash"))
    monkeypatch.setattr(probe, "ledger_scope", broken_scope)
    monkeypatch.setattr(probe, "kernel_api", lambda directory: nullcontext(object()))
    for operation in ("_prepare", "_exercise_local", "_finalize", "_require_empty_ledgers"):
        monkeypatch.setattr(probe, operation, lambda *args: None)

    assert probe.main() == 1
    summary = json.loads((tmp_path / "ledger-exit-failure" / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "FAILED"
    assert summary["error"]["phase"] == "synthetic-ledger-exit"


@pytest.mark.parametrize("unknown_create", [False, True])
def test_capture_launch_failure_closes_only_definitely_uncreated_intent(kernel, release, tmp_path, monkeypatch, unknown_create):
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.deerflow.container_runtime import CommandResult, DockerCLI
    from packages.contracts.deerflow_inference import inference_policy_sha256
    from services.control_plane.store import Store

    monkeypatch.syspath_prepend(str(probe.ROOT / "scripts"))
    from scripts import master_deerflow_container_watchdog_probe as old_probe

    profile = ContainerProfile(IMAGE_ID, ATTEMPT, INSTANCE)
    release = {**release, "profile_template_sha256": profile.template_sha256(),
               "egress_policy_sha256": inference_policy_sha256()}
    monkeypatch.setattr(probe, "_image_profile", lambda cli, attempt_id, instance_id, deadline:
                        ContainerProfile(IMAGE_ID, attempt_id, instance_id))
    monkeypatch.setattr(old_probe, "_process_created", lambda pid: 1201)
    owned, summary = {}, {"cleanup": {}}
    probe._prepare(kernel, tmp_path, release, owned, summary)
    order, generation = owned["order"], owned["generation"]
    db = Store()
    assert db.get("attempts", order.attempt_id)["deerflow_container"]["state"] == "REGISTERED"

    def launch_failed(argv):
        if unknown_create:
            generation.runtime._intent.write_text("{}", encoding="utf-8")
        raise OSError("Synthetic Worker capture creation failed")

    seen = []

    def absence(cli, args, *, cleanup, validate_output=None, **kwargs):
        name = generation.runtime.profile.name
        assert cleanup is True and args[:3] == ("container", "inspect", name)
        assert db.get("policy_grants", summary["grant_id"])["status"] == "REVOKED"
        seen.append(args)
        result = CommandResult(1, b"", f"Error: No such container: {name}".encode())
        if validate_output is not None:
            validate_output(result)
        return result

    monkeypatch.setattr(old_probe, "_WorkerCapture", launch_failed)
    monkeypatch.setattr(DockerCLI, "run", absence)
    with pytest.raises(OSError, match="capture creation failed"):
        probe._exercise_worker_lost(owned, summary)
    probe.failure_cleanup(kernel, owned, generation, summary)

    attempt = db.get("attempts", order.attempt_id)
    assert attempt["status"] == "CANCELLED" and attempt["lease_expires_at"] is None
    assert db.get("policy_grants", summary["grant_id"])["status"] == "REVOKED"
    container = attempt["deerflow_container"]
    if unknown_create:
        assert container["state"] == "REGISTERED" and "failure_kernel_cleanup" not in summary
        assert attempt.get("execution_lease_closed") is not True
    else:
        assert attempt["execution_lease_closed"] is True and container["state"] == "CLOSED"
        assert container["lifecycle_receipt"] == summary["failure_kernel_cleanup"]
        assert container["lifecycle_receipt"]["process_cleanup_status"] == "NOT_CREATED"
        assert container["lifecycle_receipt"]["creation_outcome"] == "NOT_SENT" and container.get("container_id") is None
        assert len(seen) == 1 and seen[0][-1] == "{{json .Id}}"


def test_failure_after_claim_revokes_exact_node_before_cleanup_without_false_closure(monkeypatch, tmp_path):
    operations = []
    order, kernel = object(), object()
    summary = {"cleanup": {}}
    generation = probe.Generation(SimpleNamespace(_intent=tmp_path / "creation-intent.json"), create_sent=True)

    def revoke(client, selected, *, claim_key):
        assert (client, selected, claim_key) == (kernel, order, "text-broker-probe-claim")
        operations.append("revoke")
        return {"grant_status": {"owned": "REVOKED"}}

    def cleanup(selected, reason, report):
        assert (selected, reason, report) == (generation, "cancel", summary["cleanup"])
        operations.append("cleanup")
        raise ValueError("full ID remains unconfirmed")

    monkeypatch.setattr(probe, "_revoke_probe_authority", revoke)
    monkeypatch.setattr(probe, "_cleanup_generation", cleanup)
    monkeypatch.setattr(probe, "kernel_json", lambda *args, **kwargs: pytest.fail("unverified absence cannot close Kernel"))
    probe.failure_cleanup(kernel, {"order": order}, generation, summary)
    assert operations == ["revoke", "cleanup"]
    assert summary["failure_authority_revocation"] == {"grant_status": {"owned": "REVOKED"}}
    assert "kernel_cleanup" not in summary
