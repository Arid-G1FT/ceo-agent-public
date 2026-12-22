"""Exercise one owned Linux DeerFlow container with a synthetic, offline work item."""

from base64 import b64decode
import hashlib
import json
from pathlib import Path
import re
import sys
from time import monotonic, sleep
from urllib.parse import quote
from uuid import UUID, uuid4, uuid5

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.container_profile import ContainerProfile
from adapters.executors.deerflow.container_runtime import ContainerRuntime, ContainerRuntimeError, DockerCLI


HOST_PYTHON = Path(sys.executable)
IMAGE_ID = "sha256:9ba0594d8b93f3a1cc1bd366c90dd8dd144a6c50acb84bd532b2416ff7c92599"
IMAGE_FORMAT = '{"Id":{{json .Id}},"Os":{{json .Os}},"Architecture":{{json .Architecture}},"Env":{{json .Config.Env}}}'
MODEL = "offline-regional-sales"
FILES = {"brief.md": {"content_type": "text/markdown", "max_bytes": 512},
         "sales.csv": {"content_type": "text/csv", "max_bytes": 128}}
OUTPUTS = "/mnt/user-data/outputs/"
PAGE_LIMIT = 128


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def save(directory, name, data):
    with (directory / name).open("xb") as output:
        output.write(data)


def save_json(directory, name, data):
    save(directory, name, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8"))


def image_profile(cli, attempt_id, instance_id, deadline):
    profile = None

    def validate(result):
        nonlocal profile
        try:
            document = json.loads(result.stdout)
            if (result.returncode != 0 or not isinstance(document, dict)
                    or set(document) != {"Id", "Os", "Architecture", "Env"}
                    or document["Id"] != IMAGE_ID or document["Os"] != "linux"
                    or document["Architecture"] != "amd64" or not isinstance(document["Env"], list)):
                raise ValueError
            profile = ContainerProfile(IMAGE_ID, attempt_id, instance_id, image_env=tuple(document["Env"]))
        except (ValueError, RecursionError):
            raise ContainerRuntimeError("Fixed Linux amd64 image profile verification failed") from None

    result = cli.run(("image", "inspect", IMAGE_ID, "--format", IMAGE_FORMAT),
                     deadline=deadline, validate_output=validate)
    if result.error is not None or result.returncode != 0 or profile is None:
        raise ContainerRuntimeError("Fixed Docker image inspect did not verify")
    return profile


def call(runtime, method, path, body=None, *, headers=None, statuses=(200, 201), byte_limit=None):
    result = runtime.request(method, path, headers or {}, body)
    require(result["status"] in statuses, f"Unexpected Gateway HTTP {result['status']} for {method} {path}")
    raw = b64decode(result["body_base64"], validate=True)
    if byte_limit is not None:
        require(len(raw) <= byte_limit, "Artifact response exceeded its recorded size")
        return raw
    return result["status"], json.loads(raw)


def ready(runtime):
    while monotonic() < runtime.deadline:
        try:
            status, document = call(runtime, "GET", "/health/ready", statuses=(200, 503))
        except ContainerRuntimeError as error:
            # Before Uvicorn binds the port, the fixed entry returns exit 1 for connection refused.
            if str(error) not in ("Docker request failed", "Docker request failed (command failed)"):
                raise
        else:
            require(isinstance(document, dict), "Invalid Gateway readiness response")
            if status == 200:
                require(document.get("status") == "ready" and document.get("database") == "ok"
                        and document.get("checkpointer") == "ok", "SQLite Gateway is not ready")
                return document
        sleep(min(0.25, max(0, runtime.deadline - monotonic())))
    raise TimeoutError("Gateway readiness deadline elapsed")


def owned_run(document, attempt_id, marker, run_id=None):
    require(isinstance(document, dict) and document.get("thread_id") == attempt_id
            and isinstance(document.get("metadata"), dict)
            and document["metadata"].get("ceo_agent_attempt_id") == marker["ceo_agent_attempt_id"],
            "Gateway receipt belongs to another Attempt")
    if "run_id" in document:
        observed = document["run_id"]
        require(isinstance(observed, str) and str(UUID(observed)) == observed
                and (run_id is None or observed == run_id), "Invalid Gateway Run UUID")
    elif run_id is not None:
        raise ValueError("Gateway receipt lacks a Run ID")


def ordered(rows, attempt_id, run_id):
    require(isinstance(rows, list) and len(rows) < PAGE_LIMIT, "Invalid or truncated Run journal")
    cursor = 0
    for row in rows:
        require(isinstance(row, dict) and row.get("thread_id") == attempt_id and row.get("run_id") == run_id
                and type(row.get("seq")) is int and row["seq"] > cursor, "Invalid Run journal ownership or sequence")
        cursor = row["seq"]


def wait_terminal(runtime, thread, attempt_id, run_id, marker):
    base = f"{thread}/runs/{run_id}"
    while monotonic() < runtime.deadline:
        _, run = call(runtime, "GET", base)
        owned_run(run, attempt_id, marker, run_id)
        status = run.get("status")
        require(status in ("pending", "running", "success"), f"Unexpected synthetic Run status {status}")
        if status == "success":
            _, events = call(runtime, "GET", f"{base}/events?limit={PAGE_LIMIT}")
            ordered(events, attempt_id, run_id)
            terminal = [event for event in events if event.get("event_type") == "run.terminal"]
            if terminal:
                require(len(terminal) == 1 and terminal[0].get("content") == {"status": "success"},
                        "Run terminal journal conflicts with the successful receipt")
                return base, run, events
        sleep(min(0.25, max(0, runtime.deadline - monotonic())))
    raise TimeoutError("Run or durable terminal journal deadline elapsed")


def verify_messages(page, attempt_id, run_id, outputs):
    require(isinstance(page, dict) and page.get("has_more") is False, "Invalid or truncated Run message page")
    rows = page.get("data")
    ordered(rows, attempt_id, run_id)
    calls, results = {}, set()
    witnesses = []
    expected = [
        ("write_approved_file", {"name": name, "content": raw.decode("utf8")})
        for name, raw in outputs.items()
    ] + [("present_files", {"filepaths": [OUTPUTS + name for name in outputs]})]
    for row in rows:
        message = row.get("content")
        require(row.get("category") == "message" and isinstance(message, dict), "Invalid Run message")
        if row.get("event_type") == "llm.ai.response":
            metadata = row.get("metadata")
            require(isinstance(metadata, dict) and metadata.get("caller") == "lead_agent"
                    and message.get("type") == "ai" and isinstance(message.get("tool_calls"), list),
                    "Invalid lead-agent response")
            for call_data in message["tool_calls"]:
                require(isinstance(call_data, dict), "Invalid tool call")
                name, call_id = call_data.get("name"), call_data.get("id")
                index = len(calls)
                require(isinstance(call_id, str) and call_id and call_id not in calls and index < len(expected)
                        and (name, call_data.get("args")) == expected[index], "Unexpected synthetic tool call")
                if name == "present_files":
                    require(len(results) == 2, "Files were presented before both writes succeeded")
                calls[call_id] = name
                witnesses.append({"name": name, "call_id": call_id, "call_seq": row["seq"]})
        elif row.get("event_type") == "llm.tool.result":
            call_id = message.get("tool_call_id")
            # The pinned built-in presenter constructs ToolMessage without a name.
            # Bind that receipt by its known call ID and exact successful outcome.
            presenter = (isinstance(call_id, str) and calls.get(call_id) == "present_files"
                         and message.get("name") is None
                         and message.get("content") == "Successfully presented files")
            require(isinstance(call_id, str) and call_id in calls and call_id not in results
                    and (message.get("name") == calls[call_id] or presenter) and message.get("status") == "success"
                    and message.get("type") == "tool", "Tool result did not match an owned approved call")
            results.add(call_id)
            next(item for item in witnesses if item["call_id"] == call_id)["result_seq"] = row["seq"]
    require(len(calls) == len(expected) and set(calls) == results, "Native writer or presenter evidence is missing")
    return witnesses


def verify_delivery(events, outputs):
    matches = [row for row in events if row.get("event_type") == "run.delivery"]
    require(len(matches) == 1, "Expected exactly one owned Run delivery")
    row = matches[0]
    verdict = row.get("content")
    require(isinstance(verdict, dict) and verdict.get("satisfied") is True
            and isinstance(verdict.get("matched_paths"), list)
            and sorted(verdict["matched_paths"]) == sorted(OUTPUTS + name for name in outputs),
            "Native delivery omitted an approved file")
    require(row.get("content_sha256") == sha256(json.dumps(verdict, ensure_ascii=False, allow_nan=False).encode("utf8")),
            "Native delivery digest does not match its content")
    return row["seq"]


def collect_files(runtime, directory, thread, snapshot, outputs):
    require(isinstance(snapshot, dict) and snapshot.get("available") is True
            and isinstance(snapshot.get("files"), list), "Missing Run workspace changes")
    collected = {}
    for name, expected in outputs.items():
        path = OUTPUTS + name
        matches = [item for item in snapshot["files"] if isinstance(item, dict) and item.get("path") == path]
        require(len(matches) == 1, "Expected one workspace change for each approved file")
        item = matches[0]
        size, digest = item.get("size_after"), item.get("sha256_after")
        require(item.get("root") == "outputs" and item.get("status") in ("created", "modified")
                and all(item.get(flag) is False for flag in ("binary", "sensitive", "symlink"))
                and type(size) is int and 0 < size <= FILES[name]["max_bytes"]
                and digest == sha256(expected) and size == len(expected), "Unexpected workspace change metadata")
        raw = call(runtime, "GET", f"{thread}/artifacts{quote(path, safe='/')}?download=true", byte_limit=size)
        require(raw == expected and len(raw) == size and sha256(raw) == digest, "Artifact differs from its Run snapshot")
        save(directory, name, raw)
        collected[name] = {"bytes": size, "sha256": digest, "content_type": FILES[name]["content_type"]}
    return collected


def verify_absence(cli, selector):
    result = cli.run(("container", "inspect", selector, "--format", "{{json .Id}}"), cleanup=True)
    require(result.error is None and result.returncode == 1 and not result.stdout.strip()
            and result.stderr.strip() in {
                f"Error: No such container: {selector}".encode(),
                f"Error: No such object: {selector}".encode(),
                f"Error response from daemon: No such container: {selector}".encode(),
            }, "Independent Docker absence inspection did not confirm removal")


def run_probe(name, *, region="North"):
    require(sys.version_info[:3] == (3, 11, 7) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the pinned Python 3.11.7 host interpreter")
    require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name), "Invalid new evidence directory name")
    evidence = ROOT / "evidence/v2/kernel"
    require(evidence.is_dir() and evidence.resolve() == evidence, "Evidence root must stay inside the project")
    units = {"North": 3, "South": 17}.get(region)
    require(units is not None, "Unknown fixed synthetic case")
    directory = evidence / name
    directory.mkdir(mode=0o700, exist_ok=False)

    deadline = monotonic() + 120
    attempt_id, instance_id, grant_id = (str(uuid4()) for _ in range(3))
    marker = {"ceo_agent_attempt_id": attempt_id}
    prompt = f"REGION={region}; UNITS={units}. Create and present the regional brief and CSV."
    prompt_sha256 = sha256(prompt.encode("utf8"))
    outputs = {"brief.md": f"# {region} sales\n\n{region} delivered {units} units.\n".encode("utf8"),
               "sales.csv": f"region,units\r\n{region},{units}\r\n".encode("utf8")}
    summary = {"review_note": "未经人工抽验", "status": "FAILED", "image_id": IMAGE_ID,
               "attempt_id": attempt_id, "instance_id": instance_id, "synthetic_grant_id": grant_id,
               "region": region, "units": units, "external_provider_requests": 0,
               "kernel_integration": "NOT_COMPLETED", "native_lease": "UNAVAILABLE",
               "container_cleanup": "NOT_STARTED", "independent_absence": "UNVERIFIED"}
    runtime = container_id = None
    phase = "image"
    try:
        cli = DockerCLI(directory, timeout=10)
        profile = image_profile(cli, attempt_id, instance_id, deadline)
        runtime = ContainerRuntime(profile, directory, cli, deadline=deadline)
        summary["container_cleanup"] = "UNAVAILABLE"
        phase = "create"
        container_id = runtime.create()
        summary["container_id"] = container_id
        phase = "start-and-install"
        require(runtime.start() == container_id, "Docker start returned a different container")
        binding = {"attempt_id": attempt_id, "instance_id": instance_id, "container_id": container_id,
                   "grant_id": grant_id, "prompt_sha256": prompt_sha256, "mode": "regional-sales-fixture", "files": FILES}
        runtime.install(binding)
        phase = "readiness-and-binding"
        ready_runtime = ContainerRuntime(profile, directory, cli, deadline=min(deadline, monotonic() + 30))
        save_json(directory, "readiness.json", ready(ready_runtime))
        _, observed = call(runtime, "GET", "/api/ceo-agent/output-binding")
        expected = {key: binding[key] for key in ("attempt_id", "instance_id", "container_id", "grant_id")}
        files_wire = json.dumps(FILES, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        expected.update(files_sha256=sha256(files_wire.encode("utf8")), input_sha256=prompt_sha256)
        require(observed == expected, "Gateway output binding differs from the host-held synthetic binding")
        save_json(directory, "writer-binding.json", observed)

        phase = "thread-and-run"
        thread = f"/api/threads/{attempt_id}"
        _, created = call(runtime, "POST", "/api/threads", {"thread_id": attempt_id, "metadata": marker})
        owned_run(created, attempt_id, marker)
        require(isinstance(created.get("created_at"), str) and created["created_at"], "Missing thread creation time")
        save_json(directory, "thread.json", created)
        run_body = {"input": {"messages": [{"id": str(uuid5(UUID(attempt_id), MODEL)), "role": "user", "content": prompt}]},
                    "config": {"configurable": {"model_name": MODEL}}, "metadata": marker}
        headers = {"Idempotency-Key": attempt_id}
        _, run = call(runtime, "POST", thread + "/runs", run_body, headers=headers)
        owned_run(run, attempt_id, marker)
        run_id = run["run_id"]
        summary["run_id"] = run_id
        _, replay = call(runtime, "POST", thread + "/runs", run_body, headers=headers)
        owned_run(replay, attempt_id, marker, run_id)

        phase = "run-journal"
        base, run, events = wait_terminal(runtime, thread, attempt_id, run_id, marker)
        save_json(directory, "run.json", run)
        save_json(directory, "events.json", events)
        _, messages = call(runtime, "GET", f"{base}/messages?limit={PAGE_LIMIT}")
        save_json(directory, "messages.json", messages)
        summary["tools"] = verify_messages(messages, attempt_id, run_id, outputs)
        summary["delivery_seq"] = verify_delivery(events, outputs)
        summary["events"] = len(events)
        phase = "artifact-readback"
        _, changes = call(runtime, "GET", base + "/workspace-changes?include_diff=false")
        save_json(directory, "workspace-changes.json", changes)
        summary["files"] = collect_files(runtime, directory, thread, changes, outputs)
        summary["status"] = "SUBMITTED_SYNTHETIC"
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        if runtime is not None:
            try:
                runtime.cleanup()
            except Exception as error:
                summary["cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
            try:
                verify_absence(cli, container_id or profile.name)
                summary["independent_absence"] = "VERIFIED"
            except Exception as error:
                summary["absence_error"] = {"type": type(error).__name__, "message": str(error)}
            if "cleanup_error" not in summary and summary["independent_absence"] == "VERIFIED":
                summary["container_cleanup"] = "REMOVAL_VERIFIED"
            else:
                summary["status"] = "FAILED"
        save_json(directory, "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "SUBMITTED_SYNTHETIC" else 1


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2, "Expected exactly one new evidence directory name")
        result = run_probe(sys.argv[1])
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        result = 1
    raise SystemExit(result)
