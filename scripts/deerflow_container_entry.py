"""Start the fixed offline DeerFlow Gateway inside its Linux container."""

import base64
from io import BytesIO
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection, HTTPException, IncompleteRead
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile
from threading import Event, Thread
import time
from uuid import UUID

from packages.contracts.deerflow import writer_files


WORK = Path("/work")
CONFIG_PATH = Path("/opt/ceo/deerflow-config.json")
HOST = "127.0.0.1"
PORT = 8001
MODEL = "offline-regional-sales"
MODES = {
    "regional-sales-fixture": (MODEL, "scripts.deerflow_writer_fixture:RegionalSalesModel"),
    "checkpoint-sales-fixture": ("offline-checkpoint-sales", "scripts.deerflow_writer_fixture:CheckpointSalesModel"),
    "text-broker": ("deepseek-v4-pro", "adapters.executors.deerflow.broker_model:BrokerChatModel"),
    "report-broker": ("deepseek-v4-pro", "adapters.executors.deerflow.report_native:ReportBrokerChatModel"),
}
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
BOOTSTRAP_WAIT_SECONDS = 30


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON has duplicate fields")
    return result


def _reject_constant(_):
    raise ValueError("JSON requires finite values")


def _read_json(stream):
    raw = stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Container input exceeds 256 KiB")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _hex_digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def _binding(value):
    identities = ("attempt_id", "instance_id", "grant_id")
    if (not isinstance(value, dict)
            or set(value) - {"planned_report_checkpoint"} != {*identities, "container_id", "prompt_sha256", "files", "mode"}
            or ("planned_report_checkpoint" in value
                and (value["mode"] != "report-broker" or value["planned_report_checkpoint"] is not True))
            or not all(_uuid(value[key]) for key in identities)
            or not all(_hex_digest(value[key]) for key in ("container_id", "prompt_sha256"))
            or value["mode"] not in MODES):
        raise ValueError("Invalid container bootstrap binding")
    files = value["files"]
    if value["mode"] == "text-broker":
        if files != {}:
            raise ValueError("Text Broker cannot approve file tools")
        return value
    if (not isinstance(files, dict) or set(files) != {"brief.md", "sales.csv"}
            or any(not isinstance(policy, dict) or set(policy) != {"max_bytes", "content_type"}
                   for policy in files.values())):
        raise ValueError("Invalid container bootstrap file policy")
    limits = {name: policy["max_bytes"] for name, policy in files.items()}
    if files != writer_files(list(files), limits, "work-order/v1"):
        raise ValueError("Invalid container bootstrap file policy")
    return value


def _read_bootstrap(work):
    path = work / "bootstrap.json"
    if path.is_symlink():
        raise ValueError("Invalid container bootstrap file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("Invalid container bootstrap file")
        return _binding(_read_json(source))


def install(stream, work=WORK):
    value = _binding(_read_json(stream))
    data = _encode(value)
    with NamedTemporaryFile(dir=work, prefix=".bootstrap-", delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        except BaseException:
            output.close()
            staged.unlink()
            raise
    try:
        os.link(staged, work / "bootstrap.json")
    except FileExistsError:
        if _read_bootstrap(work) != value:
            raise ValueError("Container bootstrap already has a different binding") from None
    finally:
        staged.unlink()


def _stop_requested(work):
    try:
        info = (work / "stop").lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size:
        raise ValueError("Invalid container stop sentinel")
    return True


def stop(work=WORK):
    try:
        descriptor = os.open(work / "stop", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not _stop_requested(work):
            raise
    else:
        os.close(descriptor)


def config_path(mode):
    if mode not in MODES:
        raise ValueError("Unknown baked Gateway mode")
    return CONFIG_PATH if mode == "regional-sales-fixture" else Path("/opt/ceo/deerflow-config-" + mode + ".json")


def gateway_config(work=WORK, *, mode="regional-sales-fixture"):
    if mode not in MODES:
        raise ValueError("Unknown baked Gateway mode")
    model, implementation = MODES[mode]
    tools = [{"name": "write_approved_file", "group": "validation",
              "use": "adapters.executors.deerflow.approved_files:write_approved_file"}]
    allowed = ["write_approved_file", "present_files"]
    if mode == "checkpoint-sales-fixture":
        tools.append({"name": "read_scope_marker", "group": "validation",
                      "use": "scripts.deerflow_scoped_fixture:read_scope_marker"})
        allowed.append("read_scope_marker")
    elif mode == "text-broker":
        tools, allowed = [], []
    restrictions = {
        "tools": {"allow": allowed},
        "skills": {"allow": []},
        "mcp_servers": {"allow": []},
        "sandbox": {"allow": False},
        "plugin_actions": {"allow": []},
        "plugin_management": {"allow": []},
    }
    config = {
        "config_version": 67,
        "models": [{"name": model, "model": model, "use": implementation}],
        "tools": tools,
        "tool_groups": [{"name": "validation"}],
        "run_events": {"backend": "db", "track_token_usage": True},
        "authorization": {"enabled": True, "fail_closed": True, "default_role": "user", "provider": {
            "use": "deerflow.authz.rbac:RbacAuthorizationProvider",
            "config": {"roles": {"user": restrictions, "admin": restrictions}},
        }},
        "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider", "allow_host_bash": False},
        "memory": {"enabled": False, "manager_class": "noop"},
        "title": {"enabled": False},
        "skills": {"path": str(work / "skills")},
        "database": {"backend": "sqlite", "sqlite_dir": str(work / "db")},
        "recursion_limit": 64,
        "max_recursion_limit": 64,
    }
    if mode == "report-broker":
        # Three native tool calls plus compaction traverse the pinned middleware chain.
        config.update(recursion_limit=180, max_recursion_limit=180)
        config["extensions"] = {"middlewares": [{"class":
            "adapters.executors.deerflow.report_native:GatewayReportMiddleware", "apply_to": "lead"}]}
    return config


def _wait_for_bootstrap(work):
    deadline = time.monotonic() + BOOTSTRAP_WAIT_SECONDS
    while not _stop_requested(work):
        try:
            return _read_bootstrap(work)
        except FileNotFoundError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Container bootstrap did not arrive")
            time.sleep(min(0.05, remaining))
    return None


def serve():
    os.umask(0o077)
    binding = _wait_for_bootstrap(WORK)
    if binding is None:
        return
    selected_config = config_path(binding["mode"])
    with selected_config.open(encoding="utf-8") as source:
        config = json.load(source, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    if config != gateway_config(WORK, mode=binding["mode"]):
        raise ValueError("Invalid baked DeerFlow configuration")
    restored = prepare_workspace(binding, WORK)
    os.environ.update(
        DEER_FLOW_PROJECT_ROOT=str(WORK), DEER_FLOW_HOME=str(WORK / "home"),
        DEER_FLOW_CONFIG_PATH=str(selected_config), DEER_FLOW_AUTH_DISABLED="1",
        GATEWAY_HOST=HOST, GATEWAY_PORT=str(PORT), GATEWAY_ENABLE_DOCS="false",
        PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
        LANGSMITH_TRACING="false", OTEL_SDK_DISABLED="true", DO_NOT_TRACK="1",
    )

    # Logs share the work tmpfs. The host supervisor owns the independent
    # deadline and cumulative output accounting.
    with (WORK / "gateway.log").open("x", encoding="utf-8") as log, redirect_stdout(log), redirect_stderr(log):
        observer = _run_gateway({**binding, **({"restored_checkpoint": restored} if restored else {})}, config)
        if binding["mode"] in ("checkpoint-sales-fixture", "report-broker"):
            from adapters.executors.deerflow import container_checkpoint_io as checkpoint

            if checkpoint.quiesce_requested(WORK):
                if getattr(observer, "native_pause_verified", False) is not True:
                    raise ValueError("Native pause must be verified before sealing")
                checkpoint.seal_quiescent(WORK, shutdown_complete=observer.gateway_shutdown_complete)
                # Keep PID 1 and its tmpfs alive until the host has exported and
                # verified the snapshot. The independent host watchdog retains
                # the original Attempt deadline throughout this wait.
                while not _stop_requested(WORK):
                    time.sleep(0.05)
    print(json.dumps({
        "attempt_id": binding["attempt_id"], "instance_id": binding["instance_id"],
        "container_id": binding["container_id"], "lease": observer.read(),
        "review_note": "未经人工抽验",
    }, ensure_ascii=False), flush=True)


class ShutdownProof:
    """Observe the actual lifespan response before allowing a sealed checkpoint."""

    def __init__(self, application, *, on_startup=None, on_shutdown=None):
        self.application = application
        self.shutdown_complete = False
        self.on_startup = on_startup
        self.on_shutdown = on_shutdown

    async def __call__(self, scope, receive, send):
        if scope["type"] != "lifespan":
            return await self.application(scope, receive, send)
        requested = False

        async def observed_receive():
            nonlocal requested
            message = await receive()
            if message["type"] == "lifespan.shutdown" and self.on_shutdown is not None:
                await self.on_shutdown()
            requested |= message["type"] == "lifespan.shutdown"
            return message

        async def observed_send(message):
            if message["type"] == "lifespan.startup.complete" and self.on_startup is not None:
                await self.on_startup()
            await send(message)
            if message["type"] == "lifespan.shutdown.complete" and requested:
                self.shutdown_complete = True
            elif message["type"] == "lifespan.shutdown.failed":
                self.shutdown_complete = False

        return await self.application(scope, observed_receive, observed_send)


def _run_gateway(binding, config):
    import uvicorn

    from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
    from adapters.executors.deerflow.lifecycle_observer import begin_observation
    from adapters.executors.deerflow import container_checkpoint_io as checkpoint
    from adapters.executors.deerflow import container_continuation as continuation
    from adapters.executors.deerflow.container_checkpoint_native import verify_native_checkpoint
    from adapters.executors.deerflow.output_writer import POLICY_ENV, check_writer_profile, thread_outputs
    from packages.contracts.deerflow_context import canonical, digest

    if config != gateway_config(WORK, mode=binding["mode"]):
        raise ValueError("Gateway mode differs from its baked configuration")
    if binding["mode"] == "regional-sales-fixture":
        check_writer_profile(config)
    attempt = binding["attempt_id"]
    files = binding["files"]
    if files:
        os.environ[POLICY_ENV] = canonical({
            "attempt_id": attempt, "root": str(thread_outputs(WORK / "home", attempt)), "files": files,
        })
    from app.gateway.app import app

    writer_binding = {key: binding[key] for key in ("attempt_id", "instance_id", "container_id", "grant_id")}
    writer_binding.update(files_sha256=digest(canonical(files)), input_sha256=binding["prompt_sha256"])
    observer = begin_observation(attempt)
    restored = binding.get("restored_checkpoint")
    bootstrap = {name: value for name, value in binding.items() if name != "restored_checkpoint"}

    async def verified_startup():
        if restored:
            native = await verify_native_checkpoint(app.state.checkpointer, restored["identity"])
            checkpoint._write_record(WORK / "native-restore-proof.json", native)

    async def verified_shutdown():
        if binding["mode"] in ("checkpoint-sales-fixture", "report-broker") and checkpoint.quiesce_requested(WORK):
            identity = checkpoint.requested_identity(WORK)
            if identity["attempt_id"] != attempt:
                raise ValueError("Native pause belongs to a different Attempt")
            native = await verify_native_checkpoint(app.state.checkpointer, identity)
            checkpoint._write_record(WORK / "native-pause-proof.json", native)
            observer.native_pause_verified = True

    async def authorize_continuation(candidate):
        if not restored or _read_bootstrap(WORK) != bootstrap:
            return False
        proof = continuation.native_restore_proof(WORK, bootstrap)
        if (proof is None or proof["identity"] != restored["identity"]
                or proof["snapshot_sha256"] != restored["sha256"] or proof["snapshot_bytes"] != restored["bytes"]):
            return False
        return continuation.begin_continuation(WORK, proof, candidate)

    application = single_attempt_app(app, attempt, MODES[binding["mode"]][0], binding["prompt_sha256"], list(files),
                                     writer_binding=writer_binding if files else None, resource_observer=observer,
                                     continuation_authorizer=authorize_continuation if binding["mode"] in ("checkpoint-sales-fixture", "report-broker") else None,
                                     allow_initial_dispatch=not restored)
    proof = ShutdownProof(application, on_startup=verified_startup, on_shutdown=verified_shutdown)
    server = uvicorn.Server(uvicorn.Config(proof, host=HOST, port=PORT, log_level="warning",
                                           access_log=False, lifespan="on", proxy_headers=False))
    finished = Event()
    invalid_stop = Event()

    def watch_stop():
        while not finished.wait(0.1):
            try:
                stopping = _stop_requested(WORK) or (
                    binding["mode"] in ("checkpoint-sales-fixture", "report-broker") and checkpoint.quiesce_requested(WORK))
            except (OSError, ValueError):
                invalid_stop.set()
                stopping = True
            if stopping:
                server.should_exit = True
                return

    watcher = Thread(target=watch_stop, daemon=True)
    watcher.start()
    try:
        server.run()
    finally:
        finished.set()
        watcher.join()
    if not server.started or invalid_stop.is_set():
        raise RuntimeError("Dedicated Gateway startup or stop failed")
    observer.gateway_shutdown_complete = proof.shutdown_complete
    return observer


def request(stream):
    message = _read_json(stream)
    if not isinstance(message, dict) or set(message) != {"method", "path", "headers", "body"}:
        raise ValueError("Invalid container request structure")
    method, path, headers, body = (message[key] for key in ("method", "path", "headers", "body"))
    if (method not in ("GET", "POST") or not isinstance(path, str)
            or not re.fullmatch(r"/[!-~]*", path) or path.startswith("//") or any(c in path for c in "#\\")
            or (body is not None and (method != "POST" or not isinstance(body, dict)))):
        raise ValueError("Expected a fixed-loopback HTTP GET or POST")
    if (not isinstance(headers, dict) or set(headers) - {"Content-Type", "Idempotency-Key"}
            or headers.get("Content-Type", "application/json") != "application/json"
            or ("Idempotency-Key" in headers and (method != "POST" or not _uuid(headers["Idempotency-Key"])))):
        raise ValueError("Invalid container request headers")
    payload = _encode(body) if body is not None else None
    if payload is not None:
        headers.setdefault("Content-Type", "application/json")
    connection = HTTPConnection(HOST, PORT, timeout=10)
    try:
        connection.request(method, path, body=payload, headers=headers)
        with connection.getresponse() as response:
            try:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            except IncompleteRead as error:
                raise ValueError("Incomplete container response") from error
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("Container response exceeds 16 MiB")
            if response.length:
                raise ValueError("Incomplete container response")
            content_type = response.getheader("Content-Type")
            returned = {}
            if isinstance(content_type, str) and re.fullmatch(r"[ -~]{1,256}", content_type):
                returned["content-type"] = content_type
            return {"status": response.status, "headers": returned, "body_base64": base64.b64encode(raw).decode("ascii")}
    finally:
        connection.close()


def provider_mailbox(command, stream, work=WORK):
    from adapters.executors.deerflow.container_broker import (
        MAX_ENVELOPE_BYTES, decode_envelope, pull_report_request, pull_request, push_report_response, push_response,
        read_report_tool_receipt,
    )

    binding = _read_bootstrap(work)
    if _stop_requested(work):
        raise ValueError("Provider mailbox is unavailable in this Gateway")
    if command in ("report-pull", "report-push", "report-tool"):
        if binding["mode"] != "report-broker":
            raise ValueError("Report mailbox requires its dedicated mode")
        value = decode_envelope(stream.read(MAX_ENVELOPE_BYTES + 1))
        if command == "report-tool":
            if set(value) != {"run_id", "call_id"}:
                raise ValueError("Report tool lookup requires its Run and call identity")
            return {"receipt": read_report_tool_receipt(
                work, binding["attempt_id"], value["run_id"], value["call_id"])}
        identity = {"run_id": value.get("run_id"), "prompt_sha256": binding["prompt_sha256"]}
        if command == "report-pull":
            if set(value) != {"run_id"}:
                raise ValueError("Report mailbox pull requires only its Run identity")
            return {"request": pull_report_request(work, **identity)}
        push_report_response(work, value, **identity)
        return {"accepted": value["request_id"]}
    if binding["mode"] != "text-broker":
        raise ValueError("Text mailbox requires its dedicated mode")
    if command == "provider-pull":
        return {"request": pull_request(work, prompt_sha256=binding["prompt_sha256"])}
    if command == "provider-push":
        value = decode_envelope(stream.read(MAX_ENVELOPE_BYTES + 1))
        push_response(work, value, prompt_sha256=binding["prompt_sha256"])
        return {"accepted": value["request_id"]}
    raise ValueError("Unknown Provider mailbox operation")


_REPORT_RESTORE = "report-restore-stage.json"


def report_restore_stage(value, manifest, binding=None):
    from adapters.executors.deerflow.container_broker import _report_resume
    from packages.contracts.deerflow_report import _file_receipt, report_policy

    if (type(value) is not dict or set(value) != {"instance_id", "snapshot_sha256", "prefix", "outputs"}
            or not _uuid(value["instance_id"]) or value["snapshot_sha256"] != manifest["sha256"]):
        raise ValueError("Report stage does not match a verified snapshot")
    prefix = _report_resume(value["prefix"])
    if prefix["parent_run_id"] != manifest["identity"]["parent_run_id"]:
        raise ValueError("Report stage source Run differs from its checkpoint")
    files = (binding["files"] if binding else writer_files(["brief.md", "sales.csv"], {
        key: report_policy()["max_response_bytes"] for key in ("brief.md", "sales.csv")}, "work-order/v1"))
    if binding and (binding["instance_id"] != value["instance_id"] or binding["prompt_sha256"] != prefix["prompt_sha256"]):
        raise ValueError("Report stage differs from the installed target")
    outputs = value["outputs"]
    if type(outputs) is not dict or not outputs or not outputs.keys() <= files.keys():
        raise ValueError("Restored report outputs differ from the approved manifest")
    for name, item in outputs.items():
        if (type(item) is not dict or set(item) != {"sha256", "content"}
                or not _hex_digest(item["sha256"]) or type(item["content"]) is not str
                or _file_receipt(name, item["content"].encode("utf-8"), files)["sha256"] != item["sha256"]):
            raise ValueError("Restored report output differs from its source digest")
    return value


def prepare_workspace(binding, work=WORK):
    from adapters.executors.deerflow import container_checkpoint_io as checkpoint

    _binding(binding)
    receipt = checkpoint.restore_receipt(work)
    stage_path = work / _REPORT_RESTORE
    report_stage = None
    if os.path.lexists(stage_path):
        if receipt is None or binding["mode"] != "report-broker":
            raise ValueError("Unexpected staged report data")
        report_stage = report_restore_stage(_read_json(BytesIO(checkpoint._read_bytes(stage_path, MAX_REQUEST_BYTES))),
                                            receipt, binding)
    if os.path.lexists(work / checkpoint.RESTORE_MANIFEST_NAME):
        if (receipt is None or not (binding["mode"] == "checkpoint-sales-fixture" or report_stage)
                or receipt["identity"]["attempt_id"] != binding["attempt_id"]):
            raise ValueError("Gateway requires its own completed checkpoint restore")
    elif receipt is not None or os.path.lexists(work / "db"):
        raise ValueError("Gateway database has no verified restoration")
    if any(os.path.lexists(work / name) for name in ("home", "skills")):
        raise ValueError("Gateway workspace has already been initialized")
    for name in ("home", "db", "skills"):
        if name != "db" or receipt is None:
            (work / name).mkdir(mode=0o700)
    if report_stage is not None:
        from adapters.executors.deerflow.container_broker import install_report_prefix
        from adapters.executors.deerflow.output_writer import publish_approved_output

        for name, item in report_stage["outputs"].items():
            result = publish_approved_output(work / "home", binding["attempt_id"], binding["files"], name, item["content"])
            if result["sha256"] != item["sha256"]:
                raise ValueError("Published report output differs from its source")
        install_report_prefix(work, report_stage["prefix"])
        stage_path.unlink()
    return receipt


def checkpoint_command(command, stream, work=WORK):
    from adapters.executors.deerflow import container_checkpoint_io as checkpoint

    if command in ("checkpoint-quiesce", "checkpoint-status", "snapshot-export", "checkpoint-native-proof", "continuation-permit"):
        binding = _read_bootstrap(work)
        if binding["mode"] not in ("checkpoint-sales-fixture", "report-broker") or _stop_requested(work):
            raise ValueError("Checkpoint operation requires its active dedicated mode")
        if command in ("checkpoint-native-proof", "continuation-permit"):
            from adapters.executors.deerflow import container_continuation as continuation

            proof = continuation.native_restore_proof(work, binding)
            if command == "checkpoint-native-proof":
                if stream.read(1):
                    raise ValueError("Native checkpoint proof does not accept input")
                return {"proof": proof}
            continuation.install_permit(work, proof, _read_json(stream))
            return {"accepted": True}
        if command == "checkpoint-quiesce":
            identity = _read_json(stream)
            if not isinstance(identity, dict) or identity.get("attempt_id") != binding["attempt_id"]:
                raise ValueError("Checkpoint Attempt differs from its bootstrap")
            checkpoint.request_quiesce(work, identity)
            return {"accepted": True}
        if command == "checkpoint-status":
            receipt = checkpoint.checkpoint_receipt(work)
            if receipt and receipt["identity"]["attempt_id"] != binding["attempt_id"]:
                raise ValueError("Checkpoint receipt differs from its bootstrap")
            return {"receipt": receipt}
        return checkpoint.export_snapshot(work)
    if command == "restore-begin":
        checkpoint.begin_restore(work, _read_json(stream))
        return {"accepted": True}
    if command == "restore-chunk":
        value = _read_json(stream)
        if (not isinstance(value, dict) or set(value) != {"offset", "body_base64"}
                or not isinstance(value["body_base64"], str)):
            raise ValueError("Invalid checkpoint chunk envelope")
        data = base64.b64decode(value["body_base64"], validate=True)
        if base64.b64encode(data).decode("ascii") != value["body_base64"]:
            raise ValueError("Checkpoint chunk encoding is not canonical")
        checkpoint.write_restore_chunk(work, value["offset"], data)
        return {"accepted": True}
    if command == "restore-finish":
        return checkpoint.finish_restore(work)
    if command == "restore-report":
        checkpoint._require_unstarted(work)
        manifest = checkpoint.restore_receipt(work)
        if manifest is None:
            raise ValueError("Report staging requires a completed snapshot restore")
        value = report_restore_stage(_read_json(stream), manifest)
        data = _encode(value)
        if len(data) > MAX_REQUEST_BYTES:
            raise ValueError("Report stage exceeds the transfer limit")
        target = work / _REPORT_RESTORE
        if os.path.lexists(target):
            if checkpoint._read_bytes(target, MAX_REQUEST_BYTES) != data:
                raise ValueError("Conflicting report staging")
        else:
            checkpoint._write_atomic(target, data)
        return {"accepted": True}
    raise ValueError("Unknown checkpoint operation")


def main():
    command = sys.argv[1:]
    if command in ([], ["serve"]):
        serve()
    elif command == ["install"]:
        install(sys.stdin.buffer)
    elif command == ["request"]:
        print(json.dumps(request(sys.stdin.buffer), separators=(",", ":")), flush=True)
    elif command == ["stop"]:
        stop()
    elif command in (["provider-pull"], ["provider-push"], ["report-pull"], ["report-push"], ["report-tool"]):
        print(json.dumps(provider_mailbox(command[0], sys.stdin.buffer), separators=(",", ":")), flush=True)
    elif command in (["checkpoint-quiesce"], ["checkpoint-status"], ["snapshot-export"],
                     ["restore-begin"], ["restore-chunk"], ["restore-finish"], ["restore-report"],
                     ["checkpoint-native-proof"], ["continuation-permit"]):
        result = checkpoint_command(command[0], sys.stdin.buffer)
        if isinstance(result, bytes):
            sys.stdout.buffer.write(result)
            sys.stdout.buffer.flush()
        else:
            print(json.dumps(result, separators=(",", ":")), flush=True)
    else:
        raise ValueError("Invalid container command")


if __name__ == "__main__":
    try:
        main()
    except (HTTPException, OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"DeerFlow container command failed ({type(error).__name__})") from None
