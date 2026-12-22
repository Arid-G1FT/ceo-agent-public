"""Container-only continuation gate over synthetic restore metadata."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import io
import json
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID, uuid5

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
from scripts import deerflow_container_entry as entry
from tests.test_deerflow_container_continuation import CHECKPOINT, INTERRUPT, KEY, OTHER, PARENT, PROMPT, REPLY
from tests.test_deerflow_container_entry import binding, stdin


MODEL = "offline-checkpoint-sales"
SEND_FILE = "continuation-send-started.json"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


@pytest.fixture
def restored(tmp_path, binding):
    binding = {**binding, "mode": "checkpoint-sales-fixture", "prompt_sha256": sha256(PROMPT.encode()).hexdigest()}
    entry.install(stdin(binding), tmp_path)
    identity = {"attempt_id": binding["attempt_id"], "parent_run_id": PARENT, "checkpoint_id": CHECKPOINT,
                "interrupt_id": INTERRUPT, "journal_high_water": 12}
    manifest = {"identity": identity, "sha256": "d" * 64, "bytes": 16384}
    for name in ("restore-manifest.json", "restore-receipt.json"):
        (tmp_path / name).write_bytes(encoded(manifest))
    native = {"identity": identity, "native_validated": True}
    (tmp_path / "native-restore-proof.json").write_bytes(encoded(native))
    (tmp_path / "gateway.log").touch()
    proof = {"bootstrap_sha256": sha256(encoded(binding)).hexdigest(), "identity": identity,
             "snapshot_sha256": manifest["sha256"], "snapshot_bytes": manifest["bytes"], "native_validated": True}
    candidate = {**{key: identity[key] for key in ("attempt_id", "parent_run_id", "checkpoint_id", "interrupt_id")},
                 "reply_sha256": sha256(REPLY.encode("utf-8")).hexdigest(), "key": KEY, "model_name": MODEL}
    return SimpleNamespace(work=tmp_path, bootstrap=binding, native=native, proof=proof, candidate=candidate,
                           envelope={"bootstrap_sha256": proof["bootstrap_sha256"], "candidate": candidate})


def command(case, operation, value=None):
    return entry.checkpoint_command(operation, io.BytesIO() if value is None else stdin(value), case.work)


@pytest.fixture
def permit():
    from adapters.executors.deerflow import container_continuation
    return container_continuation


def test_native_proof_exports_only_verified_restore_metadata_without_a_database(restored):
    assert command(restored, "checkpoint-native-proof") == {"proof": restored.proof}
    assert not (restored.work / "db").exists()
    (restored.work / "native-restore-proof.json").unlink()
    assert command(restored, "checkpoint-native-proof") == {"proof": None}


@pytest.mark.parametrize("tamper", ["restore-receipt.json", "native-restore-proof.json"])
def test_native_proof_cannot_confirm_drifted_restore_metadata(restored, tamper):
    path = restored.work / tamper
    value = json.loads(path.read_bytes())
    value["identity"]["checkpoint_id"] = OTHER
    path.write_bytes(encoded(value))
    with pytest.raises(ValueError):
        command(restored, "checkpoint-native-proof")
    with pytest.raises(ValueError):
        command(restored, "continuation-permit", restored.envelope)


def test_install_requires_ready_native_proof_and_exact_bootstrap(restored):
    proof = restored.work / "native-restore-proof.json"
    proof.unlink()
    with pytest.raises(ValueError):
        command(restored, "continuation-permit", restored.envelope)
    proof.write_bytes(encoded(restored.native))
    for changed_bootstrap in ({"instance_id": OTHER}, {"container_id": "f" * 64},
                              {"prompt_sha256": "e" * 64}, {"grant_id": OTHER}):
        bound_elsewhere = sha256(encoded(restored.bootstrap | changed_bootstrap)).hexdigest()
        with pytest.raises(ValueError):
            command(restored, "continuation-permit", restored.envelope | {"bootstrap_sha256": bound_elsewhere})
    assert not (restored.work / SEND_FILE).exists()
    assert command(restored, "continuation-permit", restored.envelope) == {"accepted": True}


def test_permit_install_is_exactly_replayable_and_rejects_other_candidates(restored):
    for _ in range(2):
        assert command(restored, "continuation-permit", restored.envelope) == {"accepted": True}
    for changed in ({"checkpoint_id": OTHER}, {"parent_run_id": OTHER}, {"interrupt_id": "1" * 32},
                    {"key": OTHER}, {"reply_sha256": "0" * 64}, {"model_name": "other"}, {"reply": REPLY}):
        with pytest.raises(ValueError):
            command(restored, "continuation-permit", restored.envelope | {"candidate": restored.candidate | changed})
    assert command(restored, "continuation-permit", restored.envelope) == {"accepted": True}


def test_concurrent_gate_only_forwards_one_exact_tuple(restored, permit):
    assert command(restored, "continuation-permit", restored.envelope) == {"accepted": True}
    assert not permit.begin_continuation(restored.work, restored.proof, restored.candidate | {"key": OTHER})
    ready = Barrier(2)

    def admit():
        ready.wait(timeout=5)
        return permit.begin_continuation(restored.work, restored.proof, restored.candidate)

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = [workers.submit(admit) for _ in range(2)]
        assert sorted(item.result(timeout=10) for item in pending) == [False, True]
    send = (restored.work / SEND_FILE).read_text(encoding="utf-8")
    assert json.loads(send)["state"] == "SEND_STARTED" and REPLY not in send
    assert command(restored, "continuation-permit", restored.envelope) == {"accepted": True}
    assert not permit.begin_continuation(restored.work, restored.proof, restored.candidate)


def test_restored_gateway_blocks_initial_dispatch_and_second_post_after_failed_reply(restored, permit):
    attempt = restored.bootstrap["attempt_id"]
    thread = f"/api/threads/{attempt}"
    runs = thread + "/runs"
    forwarded = []

    async def upstream(scope, receive, send):
        request = Request(scope, receive)
        if request.method == "POST":
            assert json.loads((restored.work / SEND_FILE).read_bytes())["state"] == "SEND_STARTED"
            forwarded.append(await request.json())
        await JSONResponse({"accepted": False}, status_code=503 if request.method == "POST" else 200)(scope, receive, send)

    async def authorize(candidate):
        proof = command(restored, "checkpoint-native-proof")["proof"]
        return permit.begin_continuation(restored.work, proof, candidate)

    def client():
        return TestClient(single_attempt_app(upstream, attempt, MODEL, restored.bootstrap["prompt_sha256"],
                                             continuation_authorizer=authorize, allow_initial_dispatch=False))

    owner = {"ceo_agent_attempt_id": attempt}
    config = {"configurable": {"model_name": MODEL}}
    resume = {"command": {"resume": {INTERRUPT: REPLY}}, "checkpoint_id": CHECKPOINT,
              "metadata": {**owner, "ceo_parent_run_id": PARENT, "ceo_checkpoint_id": CHECKPOINT,
                           "ceo_continuation_key": KEY}, "config": config}
    initial = {"metadata": owner, "config": config, "input": {"messages": [{"id": str(uuid5(UUID(attempt), MODEL)),
               "role": "user", "content": PROMPT}]}}
    send_headers = {"Idempotency-Key": KEY}
    gateway = client()
    assert gateway.get(thread + "/state").status_code == 200
    assert gateway.post("/api/threads", json={"thread_id": attempt, "metadata": owner}).status_code == 403
    assert gateway.post(runs, json=initial, headers={"Idempotency-Key": attempt}).status_code == 403
    assert gateway.post(runs, json=resume, headers=send_headers).status_code == 403
    assert command(restored, "continuation-permit", restored.envelope) == {"accepted": True}
    assert gateway.post(runs, json=resume, headers=send_headers).status_code == 503
    assert client().post(runs, json=deepcopy(resume), headers=send_headers).status_code == 403
    assert forwarded == [resume]


def test_stop_blocks_permit_installation_even_with_native_proof(restored):
    entry.stop(restored.work)
    with pytest.raises(ValueError):
        command(restored, "continuation-permit", restored.envelope)
