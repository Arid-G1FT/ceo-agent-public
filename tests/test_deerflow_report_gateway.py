"""Exercise the pinned official Gateway graph and its report mailbox offline."""
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / ".tools/deerflow-ec3f3d4/backend"
PYTHON = BACKEND / ".venv/Scripts/python.exe"


if __name__.startswith(("test_", "tests.")):
    from tests.test_deerflow_report_broker import case, history, report_case
    from tests.test_deerflow_broker_authority import bridge, isolated_sqlite


def test_official_gateway_report_calls_native_tools_and_compacts_once():
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
    result = subprocess.run([str(PYTHON), "-B", str(Path(__file__).resolve()), "--probe"], cwd=BACKEND, env=env,
                            capture_output=True, text=True, encoding="utf8", errors="replace", timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OFFICIAL_REPORT_GATEWAY_OK" in result.stdout


def test_pinned_gateway_restarts_at_native_report_checkpoint(monkeypatch):
    from hashlib import sha256
    import json
    from shutil import copyfile
    import sqlite3
    from tempfile import TemporaryDirectory

    from adapters.executors.deerflow import container_checkpoint as native
    from adapters.executors.deerflow import container_checkpoint_io as channel
    from packages.contracts.deerflow_context import canonical

    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
    with TemporaryDirectory(prefix="dot-report-cutover-", dir=BACKEND) as temp:
        source, target = Path(temp) / "source", Path(temp) / "target"
        source.mkdir()
        target.mkdir()
        def gateway(phase, path):
            result = subprocess.run([str(PYTHON), "-B", str(Path(__file__).resolve()), "--cutover", phase, str(path)],
                                    cwd=BACKEND, env=env, capture_output=True, text=True, encoding="utf8",
                                    errors="replace", timeout=75)
            assert result.returncode == 0, result.stdout + result.stderr
        gateway("source", source)
        assert len(list(source.glob("report-request-*.json"))) == 1
        prior_mail = {p.name: sha256(p.read_bytes()).hexdigest() for p in source.glob("report-*.json")}
        original = json.loads((source / "cutover.json").read_bytes())
        from contextlib import closing
        with closing(sqlite3.connect((source / "db/deerflow.db").as_uri() + "?mode=ro", uri=True)) as db:
            high, = db.execute("SELECT MAX(seq) FROM run_events WHERE run_id=?", (original["run"],)).fetchone()
        pause = native.CheckpointIdentity(original["attempt"], original["run"], original["checkpoint"],
                                          original["interrupt"], high)
        monkeypatch.setattr(native, "SCHEMA_BASELINE_PATH", ROOT / "deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json")
        from dataclasses import asdict
        channel.request_quiesce(source, asdict(pause))
        sealed = channel.seal_quiescent(source, shutdown_complete=True)
        copyfile(source / "cutover.json", target / "cutover.json")
        (target / "probe-snapshot.bin").write_bytes(channel.export_snapshot(source))
        (target / "probe-manifest.json").write_text(canonical(sealed), "utf8")
        # Native thread_data persists absolute output paths. A replacement
        # container presents the same internal mount path on fresh storage.
        retired = Path(temp) / "retired"
        assert all(path.resolve().parent == Path(temp).resolve() for path in (source, target, retired))
        source.rename(retired)
        target.rename(source)
        gateway("target", source)
        assert sorted(p.name for p in source.glob("report-request-*.json")) == [
            f"report-request-{index}.json" for index in range(2, 6)]
        assert {p.name: sha256(p.read_bytes()).hexdigest() for p in retired.glob("report-*.json")} == prior_mail
        outcome = json.loads((source / "cutover-result.json").read_bytes())
        assert outcome["resumed"] != outcome["prior"]
        print("REPORT_NATIVE_CUTOVER_OK", json.dumps(outcome, sort_keys=True))


def probe(shared=None, cutover=None, directory=None):
    from contextlib import nullcontext
    from hashlib import sha256
    from io import BytesIO
    import json
    from tempfile import TemporaryDirectory
    from time import monotonic, sleep
    from uuid import UUID, uuid4, uuid5

    sys.path[:0] = [str(ROOT), str(BACKEND)]
    from scripts import deerflow_container_entry as entry
    from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
    from adapters.executors.deerflow.output_writer import POLICY_ENV, thread_outputs
    from adapters.executors.deerflow.container_broker import MODEL, make_report_response
    from packages.contracts.deerflow_context import canonical
    from fastapi.testclient import TestClient

    with (TemporaryDirectory(prefix="dot-report-gateway-") if shared is None and directory is None else nullcontext(directory or shared)) as temp:
        work = Path(temp)
        prompt = "Write a synthetic sales brief and CSV for South."
        prompt_hash = sha256(prompt.encode()).hexdigest()
        attempt = str(uuid4())
        files = {"brief.md": {"max_bytes": 512, "content_type": "text/markdown"},
                 "sales.csv": {"max_bytes": 128, "content_type": "text/csv"}}
        content = {"brief.md": "# South report\n\n17 units.\n", "sales.csv": "region,units\nSouth,17\n"}
        binding = dict(attempt_id=attempt, instance_id=str(uuid4()), grant_id=str(uuid4()), container_id="a"*64,
                       mode="report-broker", files=files, prompt_sha256=prompt_hash)
        if shared is not None:
            seed = json.loads((work / "probe-input.json").read_bytes())
            attempt, prompt = seed["binding"]["attempt_id"], seed["prompt"]
            binding, files = seed["binding"], seed["binding"]["files"]
            prompt_hash = sha256(prompt.encode()).hexdigest()
            assert binding["prompt_sha256"] == prompt_hash
        restored = json.loads((work / "cutover.json").read_bytes()) if cutover == "target" else None
        if restored:
            binding.update(attempt_id=restored["attempt"], container_id="b"*64)
            attempt = binding["attempt_id"]
        if cutover:
            binding["planned_report_checkpoint"] = True
        entry.WORK = work
        manifest = None
        if restored:
            from adapters.executors.deerflow import container_checkpoint as native
            from adapters.executors.deerflow import container_checkpoint_io as channel
            native.SCHEMA_BASELINE_PATH = ROOT / "deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json"
            manifest = json.loads((work / "probe-manifest.json").read_bytes())
            snapshot = (work / "probe-snapshot.bin").read_bytes()
            channel.begin_restore(work, manifest)
            for offset in range(0, len(snapshot), channel.CHUNK_BYTES):
                channel.write_restore_chunk(work, offset, snapshot[offset:offset + channel.CHUNK_BYTES])
            assert channel.finish_restore(work) == manifest
            stage = {"instance_id": binding["instance_id"], "snapshot_sha256": manifest["sha256"],
                     "prefix": {"parent_run_id": restored["run"], "prompt_sha256": prompt_hash,
                                "slots": 1, "previous_delivery_sha256": restored["delivery_sha256"],
                                "summary": False, "source_seal_sha256": restored["test_seal_sha256"]},
                     "outputs": {"brief.md": {"sha256": restored["brief_sha"], "content": restored["brief_text"]}}}
            assert entry.checkpoint_command("restore-report", BytesIO(canonical(stage).encode()), work) == {"accepted": True}
        entry.install(BytesIO(canonical(binding).encode()), work)
        assert entry.prepare_workspace(binding, work) == manifest
        config = work / "gateway.json"
        config.write_text(canonical(entry.gateway_config(work, mode="report-broker")), "utf8")
        home = work / "home"
        output_root = thread_outputs(home, attempt)
        os.environ.update(DEER_FLOW_PROJECT_ROOT=str(work), DEER_FLOW_HOME=str(home), DEER_FLOW_CONFIG_PATH=str(config),
            DEER_FLOW_AUTH_DISABLED="1", GATEWAY_HOST="127.0.0.1", PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1", LANGSMITH_TRACING="false", OTEL_SDK_DISABLED="true", DO_NOT_TRACK="1",
            HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home))
        os.environ[POLICY_ENV] = canonical({"attempt_id": attempt, "root": str(output_root), "files": files})
        from app.gateway.app import app

        idem = str(uuid4()) if restored else attempt

        candidate = None
        if restored:
            from adapters.executors.deerflow import container_continuation as continuation

            candidate = {
                "attempt_id": attempt, "parent_run_id": restored["run"], "checkpoint_id": restored["checkpoint"],
                "interrupt_id": restored["interrupt"], "model_name": MODEL, "key": idem,
                "reply_sha256": sha256(b"continue").hexdigest(),
            }

        async def permit(requested):
            if not restored or requested != candidate:
                return False
            proof = continuation.native_restore_proof(work, binding)
            return proof is not None and continuation.begin_continuation(work, proof, requested)

        guarded = single_attempt_app(app, attempt, MODEL, prompt_hash, list(files),
            continuation_authorizer=permit if cutover else None, allow_initial_dispatch=not restored)
        if restored:
            from adapters.executors.deerflow.container_checkpoint_native import verify_native_checkpoint
            from adapters.executors.deerflow.container_checkpoint_io import _write_record

            async def native_ready():
                proof = await verify_native_checkpoint(app.state.checkpointer, manifest["identity"])
                _write_record(work / "native-restore-proof.json", proof)
            guarded = entry.ShutdownProof(guarded, on_startup=native_ready)
        lead = [("write_approved_file", {"name": name, "content": text}) for name, text in content.items()]
        lead.extend([("present_files", {"filepaths": list(content)}), None])
        marker = {"ceo_agent_attempt_id": attempt}
        input_id = str(uuid5(UUID(attempt), MODEL))
        body = {"input": {"messages": [{"role": "user", "id": input_id, "content": prompt}]}, "metadata": marker,
                "config": {"configurable": {"model_name": MODEL}}}
        thread = "/api/threads/" + attempt
        lead_idx, summary = (1 if restored else 0), 0
        seen = []
        with TestClient(guarded, base_url="http://127.0.0.1") as client:
            ready = client.get("/health/ready")
            assert ready.status_code == 200, ready.text[:600]
            if restored:
                proof = entry.checkpoint_command("checkpoint-native-proof", BytesIO(), work)["proof"]
                assert proof["identity"] == manifest["identity"]
                assert proof["report_source_seal_sha256"] == restored["test_seal_sha256"]
                state = client.get(thread + "/state")
                assert state.is_success, state.text[:800]
                assert state.json()["checkpoint_id"] == restored["checkpoint"], state.text[-2200:]
                prior = client.get(thread + "/runs/" + restored["run"])
                assert prior.is_success and prior.json()["status"] == "waiting_for_input", prior.text[:800]
                original = client.get(thread + "/artifacts/mnt/user-data/outputs/brief.md?download=true")
                assert original.is_success and sha256(original.content).hexdigest() == restored["brief_sha"]
                body.pop("input")
                body.update(checkpoint_id=restored["checkpoint"], command={"resume": {restored["interrupt"]: "continue"}},
                    metadata={**marker, "ceo_parent_run_id": restored["run"], "ceo_checkpoint_id": restored["checkpoint"],
                              "ceo_continuation_key": idem})
                assert client.post(thread + "/runs", json=body, headers={"Idempotency-Key": idem}).status_code == 403
                permit_wire = {"bootstrap_sha256": proof["bootstrap_sha256"], "candidate": candidate}
                assert entry.checkpoint_command("continuation-permit", BytesIO(canonical(permit_wire).encode()), work) == {
                    "accepted": True}
            else:
                created = client.post("/api/threads", json={"thread_id": attempt, "metadata": marker})
                assert created.is_success, created.text[:800]
            created = client.post(thread + "/runs", json=body, headers={"Idempotency-Key": idem})
            assert created.is_success, created.text[:800]
            run = created.json()["run_id"]
            if restored:
                assert run != restored["run"]
            endpoint = thread + "/runs/" + run
            if shared is not None:
                replay = client.post(thread + "/runs", json=body, headers={"Idempotency-Key": attempt})
                assert replay.is_success and replay.json()["run_id"] == run
                staged = work / "probe-run.pending"
                staged.write_text(run, encoding="ascii")
                staged.replace(work / "probe-run")
            deadline = monotonic() + 55
            status = ""
            while monotonic() < deadline:
                state = client.get(endpoint)
                assert state.is_success, state.text[:800]
                status = state.json()["status"]
                if cutover == "source" and status == "waiting_for_input":
                    state = client.get(thread + "/state")
                    assert state.is_success, state.text[:800]
                    pending = state.json()
                    pause, = [item for task in pending["tasks"] for item in task["interrupts"]]
                    assert pause["value"] == {"kind": "ceo_input", "marker": "report-cutover"}
                    assert len(seen) == lead_idx == 1, (seen, pending)
                    native = entry.provider_mailbox("report-tool", BytesIO(canonical({
                        "run_id": run, "call_id": "native-call-1"}).encode()), work)["receipt"]
                    response = json.loads((work / "report-response-1.json").read_bytes())
                    assert native["request_id"] == response["request_id"]
                    assert native["response_sha256"] == response["body_sha256"]
                    item = client.get(thread + "/artifacts/mnt/user-data/outputs/brief.md?download=true")
                    assert item.is_success and item.content == content["brief.md"].encode()
                    (work / "cutover.json").write_text(canonical({
                        "attempt": attempt, "run": run, "checkpoint": pending["checkpoint_id"], "interrupt": pause["id"],
                        "brief_sha": sha256(item.content).hexdigest(), "brief_text": item.content.decode("utf8"),
                        "delivery_sha256": response["body_sha256"],
                        "test_seal_sha256": sha256(canonical(native).encode()).hexdigest()}), "utf8")
                    return
                if status == "success":
                    break
                if status in ("error", "timeout", "interrupted", "waiting_for_input", "cancelled"):
                    events = client.get(endpoint + "/events?limit=50")
                    raise AssertionError(f"Gateway {status}, slots={seen}, {state.text[:2400]}, events={events.text[-4500:]}")
                if shared is not None:
                    sleep(.025)
                    continue
                get = BytesIO(canonical({"run_id": run}).encode())
                request = entry.provider_mailbox("report-pull", get, work)["request"]
                if not request:
                    sleep(.025)
                    continue
                assert request["slot"] == len(seen) + 1 + bool(restored)
                if restored and not seen:
                    assert request["previous_delivery_sha256"] == restored["delivery_sha256"]
                kind = request["purpose"]
                seen.append(kind)
                message = {"role": "assistant", "content": ""}
                finish = "stop"
                if kind == "summary":
                    summary += 1
                    assert summary == 1 and lead_idx >= 1
                    message["content"] = "Synthetic compaction retained South, 17 units."
                else:
                    option = lead[lead_idx]
                    lead_idx += 1
                    if option:
                        name, args = option
                        message["tool_calls"] = [{"id": f"native-call-{lead_idx}", "type": "function",
                                                   "function": {"name": name, "arguments": canonical(args)}}]
                        finish = "tool_calls"
                    else:
                        assert summary == 1
                        message["content"] = "Synthetic report completed."
                result = {"id": f"fake-{len(seen)}", "object": "chat.completion", "created": 1, "model": MODEL,
                          "choices": [{"index": 0, "finish_reason": finish, "message": message}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
                response = make_report_response(request, canonical(result).encode())
                ack = entry.provider_mailbox("report-push", BytesIO(canonical(response).encode()), work)
                assert ack == {"accepted": request["request_id"]}
            assert status == "success", (status, seen)
            if restored:
                assert seen == ["lead", "summary", "lead", "lead"] and lead_idx == 4 and summary == 1, seen
                source_call = sha256(canonical([run, "native-call-1"]).encode()).hexdigest()
                assert not (work / ("report-tool-" + source_call + ".json")).exists()
            elif shared is None:
                assert len(seen) == 5 and lead_idx == 4 and summary == 1, seen
            else:
                seen = [json.loads(p.read_bytes())["purpose"] for p in sorted(work.glob("report-request-*.json"))]
                assert seen == ["lead", "lead", "summary", "lead", "lead"], seen
            for native_call, original_slot in enumerate((1, 2, 4), 1):
                if restored and native_call == 1:
                    continue
                slot = original_slot
                call_id = ("native-call-" if shared is None else "native-retry-tool-") + str(native_call)
                proof = entry.provider_mailbox("report-tool", BytesIO(canonical({
                    "run_id": run, "call_id": call_id}).encode()), work)["receipt"]
                response = json.loads((work / f"report-response-{slot}.json").read_bytes())
                assert proof["run_id"] == run and proof["attempt_id"] == attempt and proof["call_id"] == call_id
                assert proof["request_id"] == response["request_id"] and proof["response_sha256"] == response["body_sha256"]
                assert proof["name"] == ("write_approved_file" if native_call <= 2 else "present_files")
            replay = client.post(thread + "/runs", json=body, headers={"Idempotency-Key": idem})
            if restored:
                assert replay.status_code == 403
                assert client.get(endpoint).json()["run_id"] == run
            else:
                assert replay.is_success and replay.json()["run_id"] == run
            for name, value in content.items():
                item = client.get(thread + "/artifacts/mnt/user-data/outputs/" + name + "?download=true")
                assert item.is_success and item.content == value.encode()
            if restored:
                from types import SimpleNamespace
                from adapters.executors.deerflow.artifacts import collect_outputs

                def get(method, path, *, byte_limit=None):
                    assert method == "GET"
                    response = client.get(path)
                    assert response.is_success, response.text
                    return response.json() if byte_limit is None else response.content
                delivery = collect_outputs(SimpleNamespace(_request=get), {"thread_id": attempt, "run_id": run},
                                           list(files), files, retained={"brief.md": restored["brief_sha"]})
                assert [item["content"] for item, _ in delivery] == list(content.values())
            assert "Synthetic report completed." in client.get(endpoint + "/messages").text
            if shared is not None and seed.get("export_delivery") is True:
                cutoff = monotonic() + 5
                while monotonic() < cutoff:
                    events = client.get(endpoint + "/events?limit=128").json()
                    if any(item["event_type"] == "run.terminal" for item in events):
                        break
                    sleep(.05)
                else:
                    raise AssertionError("Gateway terminal journal did not settle")
                delivery = client.get(endpoint + "/events?event_types=run.delivery&limit=2")
                changes = client.get(endpoint + "/workspace-changes?include_diff=false")
                assert delivery.is_success and changes.is_success
                (work / "probe-delivery.json").write_text(json.dumps({
                    "run": client.get(endpoint).json(), "events": events, "delivery": delivery.json(),
                    "changes": changes.json()}), "utf8")
        if restored:
            (work / "cutover-result.json").write_text(canonical({"resumed": run, "prior": restored["run"],
                                                                 "checkpoint": restored["checkpoint"], "slots": seen}), "utf8")
        print("OFFICIAL_REPORT_GATEWAY_OK " + ",".join(seen))


if __name__ == "__main__" and sys.argv[1:] == ["--probe"]:
    probe()
elif __name__ == "__main__" and sys.argv[1:2] == ["--cutover"]:
    probe(cutover=sys.argv[2], directory=Path(sys.argv[3]))
elif __name__ == "__main__" and sys.argv[1:2] == ["--host-probe"]:
    import faulthandler
    faulthandler.dump_traceback_later(16, repeat=True)
    probe(Path(sys.argv[2]))


def test_official_gateway_and_host_resume_lost_first_publication(report_case, request):
    import json
    from tempfile import TemporaryDirectory
    from hashlib import sha256
    from time import monotonic, sleep
    from types import SimpleNamespace

    import pytest

    from adapters.executors.deerflow import container_broker as mailbox
    from adapters.executors.deerflow.output_writer import thread_outputs
    from adapters.executors.kimi_code import provider
    from packages.contracts.deerflow_context import canonical, dispatch_prompt
    from tests.test_deerflow_report_broker import FILES, book_state, broker, response

    case = report_case
    isolated = TemporaryDirectory(prefix="dot-host-gateway-", dir=BACKEND)
    request.addfinalizer(isolated.cleanup)
    work = Path(isolated.name)
    grant = case.attempt["deerflow_grant_id"]
    prompt = dispatch_prompt(case.order.task_input, grant)
    boot = dict(attempt_id=case.order.attempt_id, instance_id=case.runtime.profile.instance_id,
                grant_id=grant, container_id=case.runtime.container_id, mode="report-broker",
                prompt_sha256=sha256(prompt.encode()).hexdigest(), files=FILES)
    (work / "probe-input.json").write_text(canonical({"prompt": prompt, "binding": boot}), "utf8")
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
    log = work / "probe.log"
    calls = [("write_approved_file", {"name": "brief.md", "content": "# South report\n\n17 units.\n"}),
             ("write_approved_file", {"name": "sales.csv", "content": "region,units\nSouth,17\n"}),
             ("present_files", {"filepaths": sorted(FILES)})]
    with log.open("wb") as output, subprocess.Popen([str(PYTHON), "-u", "-B", str(Path(__file__).resolve()), "--host-probe",
            str(work)], cwd=BACKEND, env=env, stdout=output, stderr=subprocess.STDOUT) as child:
        try:
            start = monotonic() + 40
            while not (work / "probe-run").is_file() and child.poll() is None and monotonic() < start:
                sleep(.05)
            assert (work / "probe-run").is_file(), log.read_text("utf8", errors="replace")[-8000:]
            run = (work / "probe-run").read_text("ascii")
            case.run = case.attempt["deerflow_run_id"] = run
            lookup = {"run_id": run, "prompt_sha256": boot["prompt_sha256"]}
            mailbox_bridge = SimpleNamespace(pull=lambda: mailbox.pull_report_request(work, **lookup),
                push=lambda value: mailbox.push_report_response(work, value, **lookup))
            output_root = thread_outputs(work / "home", boot["attempt_id"])

            def observe(slot, assistant):
                call, = assistant["tool_calls"]
                identifier, function = call["id"], call["function"]
                names = json.loads(function["arguments"])
                token = sha256(canonical([slot["run_id"], identifier]).encode()).hexdigest()
                marker = work / ("report-tool-" + token + ".json")
                assert marker.is_file(), f"Missing durable report tool receipt: {identifier}"
                proof = json.loads(marker.read_bytes())
                name = function["name"]
                assert {key: proof[key] for key in ("attempt_id", "run_id", "request_id", "response_sha256",
                                                   "call_id", "name")} == {
                    "attempt_id": boot["attempt_id"], "run_id": slot["run_id"], "request_id": slot["request_id"],
                    "response_sha256": slot["delivery_sha256"], "call_id": identifier, "name": name}
                filenames = [names["name"]] if name == "write_approved_file" else sorted(FILES)
                data = {filename: (output_root / filename).read_bytes() for filename in filenames}
                return [{"call_id": identifier, "name": name, "result": proof["result"], "files": data}]

            worker = broker(case, observe)
            lead_index, seen, lost = 0, [], None
            until = monotonic() + 43
            while child.poll() is None and monotonic() < until:
                request = mailbox_bridge.pull()
                if request is None:
                    sleep(.02)
                    continue
                purpose = request["purpose"]
                assert request["slot"] == len(seen)+1
                seen.append(purpose)
                if purpose == "summary":
                    message = {"role": "assistant", "content": "Synthetic compaction retained South, 17 units."}
                    finish = "stop"
                elif lead_index == len(calls):
                    message = {"role": "assistant", "content": "Synthetic report completed."}
                    lead_index += 1
                    finish = "stop"
                else:
                    name, args = calls[lead_index]
                    lead_index += 1
                    message = {"role": "assistant", "content": "",
                               "tool_calls": [{"id": f"native-retry-tool-{lead_index}", "type": "function",
                                               "function": {"name": name, "arguments": canonical(args)}}]}
                    finish = "tool_calls"
                case.sender.body = canonical(response(message, finish=finish)).encode()
                if not lost:
                    def unavailable(_):
                        raise OSError("synthetic lost publication after Host commitment")
                    with pytest.raises(case.api.BrokerError):
                        worker.pump_report_once(SimpleNamespace(pull=mailbox_bridge.pull,push=unavailable), **lookup)
                    assert mailbox.read_report_response(work, request, **lookup) is None
                    settled = provider.load_ledger()
                    lost = settled["records"][0]["receipt_id"]
                    assert len(case.sender.requests) == 1 and case.slots[0]["delivery_sha256"]
                    worker = broker(case, observe)
                    assert worker.pump_report_once(mailbox_bridge, **lookup)
                    assert len(case.sender.requests) == 1 and provider.load_ledger() == settled
                else:
                    assert worker.pump_report_once(mailbox_bridge, **lookup)
            assert child.wait(timeout=12) == 0, log.read_text("utf8",errors="replace")[-9000:]
            assert seen == ["lead","lead","summary","lead","lead"] and len(case.sender.requests) == 5 and lost
            records = book_state(case, requests=53, tokens=53955, reserved=False)
            assert [item["receipt_id"] for item in records].count(lost) == 1
            assert all(item["reconciliation_status"] == "SETTLED" for item in records)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=12)


def test_hard_stop_native_gateway_after_settlement_does_not_replay_without_source_proof(report_case):
    from tempfile import TemporaryDirectory
    from time import monotonic, sleep
    from types import SimpleNamespace
    from uuid import uuid4

    import pytest

    from adapters.executors.deerflow import container_broker as mailbox
    from adapters.executors.kimi_code import provider
    from packages.contracts.deerflow_context import canonical, dispatch_prompt
    from tests.test_deerflow_report_broker import FILES, broker

    case = report_case
    with TemporaryDirectory(prefix="dot-report-hard-stop-", dir=BACKEND) as temp:
        work = Path(temp)
        grant = case.attempt["deerflow_grant_id"]
        prompt = dispatch_prompt(case.order.task_input, grant)
        boot = dict(attempt_id=case.order.attempt_id, instance_id=case.runtime.profile.instance_id,
                    grant_id=grant, container_id=case.runtime.container_id, mode="report-broker",
                    prompt_sha256=case.prompt_hash, files=FILES)
        (work / "probe-input.json").write_text(canonical({"prompt": prompt, "binding": boot}), "utf-8")
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
        with (work / "probe.log").open("wb") as output, subprocess.Popen(
                [str(PYTHON), "-u", "-B", str(Path(__file__).resolve()), "--host-probe", str(work)],
                cwd=BACKEND, env=env, stdout=output, stderr=subprocess.STDOUT) as child:
            try:
                end = monotonic() + 40
                while not (work / "probe-run").is_file() and child.poll() is None and monotonic() < end:
                    sleep(.03)
                assert (work / "probe-run").is_file()
                parent = (work / "probe-run").read_text("ascii")
                case.run = case.attempt["deerflow_run_id"] = parent
                scope = {"run_id": parent, "prompt_sha256": case.prompt_hash}
                request = None
                while not request and child.poll() is None and monotonic() < end:
                    request = mailbox.pull_report_request(work, **scope)
                    if request is None:
                        sleep(.03)
                assert request and child.poll() is None
                worker = broker(case)
                def hard_stop(_):
                    child.kill()
                    assert child.wait(timeout=10) != 0
                    raise OSError("simulated abrupt Gateway termination after Host settlement")
                with pytest.raises(case.api.BrokerError):
                    worker.pump_report_once(SimpleNamespace(pull=lambda: request, push=hard_stop), **scope)
                assert case.slots[0]["delivery_sha256"]
                assert mailbox.read_report_response(work, request, **scope) is None
                ledger = provider.load_ledger()
                assert ledger["records"][-1]["reconciliation_status"] == "SETTLED"
                with pytest.raises(case.api.BrokerError):
                    worker.checkpoint_source(parent, case.prompt_hash)
                successor = case.attempt["deerflow_current_run_id"] = str(uuid4())
                with pytest.raises(case.api.BrokerError):
                    broker(case).complete_report(successor, str(uuid4()), case.prompt_hash, slot=2, purpose="lead")
                assert len(case.sender.requests) == 1 and provider.load_ledger() == ledger
                assert case.history.read_bytes() == case.history_bytes
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)

def test_control_plane_to_windows_official_gateway_and_back(bridge, history, tmp_path):
    import json
    from tempfile import TemporaryDirectory
    from time import monotonic, sleep
    from types import SimpleNamespace
    from urllib.parse import urlsplit, unquote

    from adapters.executors.deerflow import container_broker as mailbox, provider_broker
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.deerflow.output_writer import thread_outputs
    from adapters.executors.deerflow.report_broker import HostReportBroker
    from adapters.executors.deerflow.container_threads import ContainerThreads
    from adapters.executors.deerflow.container_runtime import ContainerRuntime
    from adapters.executors.deerflow.worker import DeerFlowWorker
    from adapters.executors.kimi_code import provider
    from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
    from services.control_plane.store import Store
    from tests.test_deerflow_provider_broker import FakeRuntime, SyntheticSender
    from tests.test_deerflow_report_authority import make_report
    from tests.test_deerflow_report_response import response

    report = make_report(bridge, bind_run=False)
    order = report.order.model_dump(mode="json")
    files = order["task_input"]["deerflow_context"]["snapshot"]["output_policy"]
    image = order["task_input"]["deerflow_execution_manifest"]["snapshot"]["image_id"]
    root = tmp_path / "windows-host-runtime"
    root.mkdir()
    runtime = FakeRuntime(root, ContainerProfile(image, report.attempt_id, report.owner["instance_id"]))
    runtime.container_id = report.owner["container_id"]
    prompt = dispatch_prompt(order["task_input"], report.grant_id)
    boot = dict(attempt_id=report.attempt_id, instance_id=runtime.profile.instance_id, grant_id=report.grant_id,
                container_id=runtime.container_id, mode="report-broker", prompt_sha256=digest(prompt), files=files)
    expected = {"brief.md": "# South report\n\n17 units.\n", "sales.csv": "region,units\nSouth,17\n"}
    historic = history.read_bytes()
    with TemporaryDirectory(prefix="dot-report-cloud-chain-", dir=BACKEND) as temp:
        work = Path(temp)
        (work / "probe-input.json").write_text(canonical({"prompt": prompt, "binding": boot,
                                                          "export_delivery": True}), "utf8")
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
        log = work / "probe.log"
        with log.open("wb") as output, subprocess.Popen(
                [str(PYTHON), "-u", "-B", str(Path(__file__).resolve()), "--host-probe", str(work)],
                cwd=BACKEND, env=env, stdout=output, stderr=subprocess.STDOUT) as child:
            try:
                limit = monotonic() + 39
                while not (work / "probe-run").is_file() and child.poll() is None and monotonic() < limit:
                    sleep(.03)
                assert (work / "probe-run").is_file(), log.read_text("utf8", errors="replace")[-5000:]
                run = (work / "probe-run").read_text("ascii")
                owner = {key: report.owner[key] for key in ("identity", "lease_id", "fencing_token")}
                accepted = report.client.post(report.host_path + "/deerflow-run", json={**owner, "run_id": run})
                assert accepted.status_code == 200 and accepted.json()["run_id"] == run
                scope = {"run_id": run, "prompt_sha256": boot["prompt_sha256"]}
                output_dir = thread_outputs(work / "home", report.attempt_id)

                def observe(slot, message):
                    call, = message["tool_calls"]
                    name = call["function"]["name"]
                    args = json.loads(call["function"]["arguments"])
                    raw = mailbox.read_report_tool_receipt(work, report.attempt_id, run, call["id"])
                    assert raw and raw["request_id"] == slot["request_id"]
                    assert raw["response_sha256"] == slot["delivery_sha256"]
                    keys = [args["name"]] if name == "write_approved_file" else args["filepaths"]
                    return [{"call_id": call["id"], "name": name, "result": raw["result"],
                             "files": {key: (output_dir / key).read_bytes() for key in keys}}]

                writer = SyntheticSender(provider_broker)
                broker = HostReportBroker(report.client, order, runtime, writer, observe_tool=observe)
                bridge = SimpleNamespace(pull=lambda: mailbox.pull_report_request(work, **scope),
                    push=lambda result: mailbox.push_report_response(work, result, **scope))
                expected_turns = [
                    ("write_approved_file", {"name": "brief.md", "content": expected["brief.md"]}),
                    ("write_approved_file", {"name": "sales.csv", "content": expected["sales.csv"]}),
                    "Synthetic compaction retained South, 17 units.",
                    ("present_files", {"filepaths": sorted(files)}),
                    "Synthetic report completed.",
                ]
                finished = 0
                while child.poll() is None and monotonic() < limit:
                    pending = bridge.pull()
                    if pending is None:
                        sleep(.03)
                        continue
                    assert pending["slot"] == finished + 1
                    item = expected_turns[finished]
                    body = {"role": "assistant", "content": item if isinstance(item, str) else ""}
                    finish = "stop"
                    if isinstance(item, tuple):
                        name, arguments = item
                        call_id = "native-retry-tool-" + str(sum(isinstance(turn, tuple) for turn in expected_turns[:finished + 1]))
                        body["tool_calls"] = [{"id": call_id, "type": "function",
                                              "function": {"name": name, "arguments": canonical(arguments)}}]
                        finish = "tool_calls"
                    writer.body = canonical(response(body, finish=finish)).encode()
                    assert broker.pump_report_once(bridge, **scope)
                    finished += 1
                assert child.wait(timeout=8) == 0, log.read_text("utf8", errors="replace")[-6000:]
                assert finished == len(expected_turns) == len(writer.requests)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=8)

        native = json.loads((work / "probe-delivery.json").read_bytes())
        thread = f"/api/threads/{report.attempt_id}"
        run_path = thread + "/runs/" + run
        class EvidenceTransport(ContainerThreads):
            def owned_container(self):
                return {"attempt_id": runtime.profile.attempt_id, "instance_id": runtime.profile.instance_id,
                        "container_id": runtime.container_id, "image_id": runtime.profile.image_id,
                        "profile_sha256": ContainerRuntime._profile_digest(runtime.profile)}

            def _request(self, method, path, body=None, *, byte_limit=None, **kwargs):
                assert method == "GET" and body is None
                if path == run_path:
                    return native["run"]
                if path == run_path + "/events?event_types=run.delivery&limit=2":
                    return native["delivery"]
                if path == run_path + "/workspace-changes?include_diff=false":
                    return native["changes"]
                if path.startswith(run_path + "/events?limit=128"):
                    after = int(path.split("&after_seq=")[1]) if "&after_seq=" in path else 0
                    return [event for event in native["events"] if event["seq"] > after]
                if path.startswith(thread + "/artifacts/mnt/user-data/outputs/"):
                    name = unquote(urlsplit(path).path.rsplit("/", 1)[1])
                    assert name in expected and type(byte_limit) is int
                    raw = (output_dir / name).read_bytes()
                    assert len(raw) <= byte_limit
                    return raw
                raise AssertionError(f"Unexpected evidence request: {path}")

        worker = DeerFlowWorker(report.client, EvidenceTransport(runtime), mailbox.MODEL)
        result = worker.submit_receipt(report.order, run)
        assert result["status"] == "SUBMITTED" and len(result["artifact_ids"]) == 3
        db = Store()
        stored = [db.get("artifacts", item) for item in result["artifact_ids"]]
        assert [item["name"] for item in stored] == ["deerflow-run.json", *files]
        for item in stored[1:]:
            assert Path(item["storage_path"]).read_bytes() == expected[item["name"]].encode()
        assert worker.submit_receipt(report.order, run) == result
        assert len(writer.requests) == 5 and len(provider.load_ledger()["records"]) == 5
        assert history.read_bytes() == historic
        print(f"CLOUD_KERNEL_WINDOWS_GATEWAY_RESULT_OK {run} slots=5 outputs=2")
