from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from scripts import deerflow_l2_canary as audit


CANARY = b"sk-l2-canary-e150af59bd9d4e38bcdbb5c43d03efb1"
CONTAINER_ID = "a" * 64


def native_receipt(manifest_sha256):
    return {
        "canary_sha256": sha256(CANARY).hexdigest(),
        "manifest_sha256": manifest_sha256,
        "checks": {
            "env": {"checked": 2, "found": False},
            "image": {"checked": 6, "found": False},
            "log": {"checked": 1, "found": False},
        },
    }


def cli_receipt(path, *, stdout=b"fixture", stderr=b""):
    result = {
        "argv": ["docker.exe", "--host", "npipe:////./pipe/docker_engine", "exec"], "returncode": 0, "error": None,
        "stdin_bytes": 0, "stdin_sha256": None,
    }
    for name, stream in (("stdout", stdout), ("stderr", stderr)):
        result[f"{name}_bytes"] = len(stream)
        result[f"{name}_sha256"] = sha256(stream).hexdigest()
        result[f"{name}_base64"] = b64encode(stream).decode()
    path.write_text(json.dumps(result))
    path.with_name(path.name.replace(".result.json", ".reserved.json")).write_text(
        json.dumps({"output_bytes": 8192, "input_bytes": 0}))
    path.with_name(path.name.replace(".result.json", ".usage.json")).write_text(
        json.dumps({"output_bytes": len(stdout) + len(stderr)}))


@pytest.fixture
def owned_evidence(tmp_path, monkeypatch):
    context = tmp_path / "release-context"
    (context / "payload").mkdir(parents=True)
    (context / "backend.tar").write_bytes(b"synthetic backend archive")
    (context / "Dockerfile").write_bytes(b"synthetic Dockerfile")
    (context / "payload" / "module.py").write_bytes(b"synthetic staged script")
    payloads = ("Dockerfile", "payload/module.py")
    manifest = {"files": [
        {"path": name, "bytes": len((context / name).read_bytes()),
         "sha256": sha256((context / name).read_bytes()).hexdigest()}
        for name in payloads
    ]}
    raw = json.dumps(manifest).encode()
    (context / "context-manifest.json").write_bytes(raw)
    digest = sha256(raw).hexdigest()
    monkeypatch.setattr(audit, "CONTEXT", context)
    monkeypatch.setattr(audit, "EVIDENCE", tmp_path)
    monkeypatch.setattr(audit, "verify_build_context", lambda path: digest)

    evidence = tmp_path / "this-probe"
    (evidence / "artifacts").mkdir(parents=True)
    artifact = evidence / "artifacts" / "754a6c7f-8c39-4ca9-917f-39b532a2a02f.txt"
    artifact.write_bytes(b"fixed approved fixture output")
    (evidence / "kernel-result.json").write_bytes(b'{"status":"SUBMITTED"}')
    (evidence / "docker-cli").mkdir()
    cli_log = evidence / "docker-cli" / ("business-" + "1" * 32 + ".result.json")
    (cli_log.parent / "budget.json").write_text(json.dumps({
        "per_call_output_bytes": 24 << 20, "total_output_bytes": 32 << 20, "total_input_bytes": 8 << 20,
    }))
    cli_receipt(cli_log)
    return SimpleNamespace(context=context, evidence=evidence, digest=digest, native=native_receipt(digest),
                           artifact=artifact, cli_log=cli_log)


def verify(case):
    return audit.verify_canary(CANARY, case.native, case.evidence, build_manifest_sha256=case.digest)


def cached_response(case, body, *, body_hash=None, encoded=None):
    directory = case.evidence / "provider-broker"
    directory.mkdir()
    path = directory / "967f4196-818c-58e7-a18e-3fbc85f1dd6c.json"
    value = {
        "version": "deerflow-provider-cache/v1", "binding_sha256": "d" * 64,
        "receipt_id": "00000000-0000-0000-0000-000000000001", "status": "SUCCEEDED", "http_status": 200,
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        "body_sha256": body_hash or sha256(body).hexdigest(),
        "body_base64": b64encode(body).decode() if encoded is None else encoded,
    }
    path.write_text(json.dumps(value))
    return path


def test_canary_is_fresh_ascii_and_cannot_equal_an_inherited_credential(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", CANARY.decode())
    generated = audit.new_canary()
    assert re.fullmatch(rb"sk-l2-canary-[0-9a-f]{32}", generated)
    assert generated not in {CANARY, audit.new_canary()}


def test_receipt_requires_five_covered_surfaces_and_only_the_canary_digest(owned_evidence):
    case = owned_evidence
    (case.evidence.parent / "another-probe").mkdir()
    (case.evidence.parent / "another-probe" / "kernel-result.json").write_bytes(CANARY)
    receipt = verify(case)
    assert receipt["status"] == "PASSED"
    assert receipt["canary_sha256"] == sha256(CANARY).hexdigest()
    assert set(receipt["checks"]) == {"env", "context", "log", "output", "image"}
    assert all(type(check["checked"]) is int and check["checked"] > 0 and check["found"] is False
               for check in receipt["checks"].values())
    assert CANARY.decode() not in json.dumps(receipt)


@pytest.mark.parametrize("surface", ["context", "artifact", "docker-stderr", "docker-stdout", "env", "image", "gateway-log"])
def test_any_observed_leak_fails_without_repeating_the_marker(owned_evidence, surface):
    case = owned_evidence
    if surface == "context":
        # Spans a usual streaming read boundary.
        (case.context / "backend.tar").write_bytes(b"-" * ((1 << 16) - 8) + CANARY)
    elif surface == "artifact":
        case.artifact.write_bytes(CANARY)
    elif surface in {"docker-stderr", "docker-stdout"}:
        stream = "stderr" if surface == "docker-stderr" else "stdout"
        cli_receipt(case.cli_log, **{stream: b"prefix-" + CANARY})
    else:
        key = "log" if surface == "gateway-log" else surface
        case.native["checks"][key]["found"] = True
    with pytest.raises(ValueError) as error:
        verify(case)
    assert CANARY.decode() not in str(error.value)


def test_decoded_cached_provider_body_is_checked_for_the_marker(owned_evidence):
    body = json.dumps({"text": "prefix " + CANARY.decode()}).encode()
    path = cached_response(owned_evidence, body)
    assert CANARY not in path.read_bytes()
    with pytest.raises(ValueError) as error:
        verify(owned_evidence)
    assert CANARY.decode() not in str(error.value)


@pytest.mark.parametrize("defect", ["invalid-base64", "wrong-digest", "oversize"])
def test_cache_body_must_verify_before_it_can_count_as_checked(owned_evidence, defect):
    body = b"x" * (65536 + 1) if defect == "oversize" else b'{"text":"approved fixture"}'
    cached_response(owned_evidence, body, body_hash="0" * 64 if defect == "wrong-digest" else None,
                    encoded="@?!" if defect == "invalid-base64" else None)
    with pytest.raises(ValueError):
        verify(owned_evidence)


@pytest.mark.parametrize("defect", ["empty-result", "missing-result", "missing-usage", "missing-reservation",
                                    "orphan-usage", "wrong-stream-digest", "wrong-usage"])
def test_docker_log_coverage_requires_complete_and_consistent_command_records(owned_evidence, defect):
    case = owned_evidence
    result = case.cli_log
    if defect == "empty-result":
        result.write_text("{}")
    elif defect == "missing-result":
        second = result.with_name("cleanup-" + "2" * 32 + ".result.json")
        cli_receipt(second)
        second.unlink()
    elif defect in {"missing-usage", "missing-reservation"}:
        suffix = "usage" if defect == "missing-usage" else "reserved"
        result.with_name(result.name.replace(".result.json", f".{suffix}.json")).unlink()
    elif defect == "orphan-usage":
        result.with_name("business-" + "2" * 32 + ".usage.json").write_text('{"output_bytes":0}')
    elif defect == "wrong-stream-digest":
        data = json.loads(result.read_bytes())
        data["stdout_sha256"] = "0" * 64
        result.write_text(json.dumps(data))
    elif defect == "wrong-usage":
        result.with_name(result.name.replace(".result.json", ".usage.json")).write_text('{"output_bytes":0}')
    with pytest.raises(ValueError):
        verify(case)


@pytest.mark.parametrize("defect", ["wrong-marker", "wrong-manifest", "missing-env", "zero-log", "short-image",
                                    "missing-output", "linked-context", "oversize-payload"])
def test_incomplete_or_unbound_checks_cannot_pass(owned_evidence, monkeypatch, defect):
    case = owned_evidence
    if defect == "wrong-marker":
        case.native["canary_sha256"] = "f" * 64
    elif defect == "wrong-manifest":
        case.native["manifest_sha256"] = "f" * 64
    elif defect == "missing-env":
        case.native["checks"].pop("env")
    elif defect == "zero-log":
        case.native["checks"]["log"]["checked"] = 0
    elif defect == "short-image":
        case.native["checks"]["image"]["checked"] -= 1
    elif defect == "missing-output":
        case.artifact.unlink()
    elif defect == "linked-context":
        original = Path.is_symlink
        archive = case.context / "backend.tar"
        monkeypatch.setattr(Path, "is_symlink", lambda path: path == archive or original(path))
    elif defect == "oversize-payload":
        (case.context / "payload" / "module.py").write_bytes(b"x" * ((1 << 20) + 1))
    with pytest.raises(ValueError):
        verify(case)


def container_observer(native, *, image_id=None, container_id=CONTAINER_ID):
    requests = []

    def run(args, **kwargs):
        requests.append((tuple(args), kwargs))
        result = SimpleNamespace(returncode=0, stdout=json.dumps(native).encode(), stderr=b"", error=None)
        kwargs["validate_output"](result)
        return result

    runtime = SimpleNamespace(start=lambda: container_id, profile=SimpleNamespace(image_id=image_id or audit.IMAGE_ID),
                              cli=SimpleNamespace(run=run), deadline=float("inf"))
    return runtime, requests


def test_container_diagnostic_uses_owned_full_id_and_hash_only_stdin(owned_evidence):
    runtime, requests = container_observer(owned_evidence.native)
    assert audit.observe_container(runtime, CANARY) == owned_evidence.native
    [(args, kwargs)] = requests
    assert args == ("exec", "-i", CONTAINER_ID, "/opt/backend/.venv/bin/python", "-I", "-B", "-")
    assert sha256(CANARY).hexdigest().encode() in kwargs["input_data"]
    assert CANARY not in kwargs["input_data"] and b64encode(CANARY) not in kwargs["input_data"]
    assert kwargs["retain_payload"] is False
    assert kwargs["deadline"] < runtime.deadline
    assert CANARY.decode() not in repr(args) and b64encode(CANARY).decode() not in repr(args)


@pytest.mark.parametrize("image_id,container_id", [("sha256:" + "b" * 64, CONTAINER_ID), (None, "a" * 12)])
def test_diagnostic_does_not_exec_foreign_image_or_partial_id(owned_evidence, image_id, container_id):
    runtime, requests = container_observer(owned_evidence.native, image_id=image_id, container_id=container_id)
    with pytest.raises(ValueError):
        audit.observe_container(runtime, CANARY)
    assert requests == []
