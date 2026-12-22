"""Cancel an in-flight official gateway Run with a controlled offline model node."""
import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_probe import gateway
from scripts.master_deerflow_run import gateway_config, kernel_api, post


MODEL = "local-cancellation-wait"
PROMPT = "Wait for cancellation of this synthetic validation Run."


def prepare_gateway(directory):
    for name in ("home", "skills", "tmp", "db"):
        (directory / name).mkdir()
    config = gateway_config(directory)
    config["models"] = [{"name": MODEL, "model": MODEL, "use": "scripts.deerflow_cancel_wait:CancellationWaitModel"}]
    config_path = directory / "config.yaml"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if k in os.environ}
    env.update(DEER_FLOW_HOME=str(directory / "home"), DEER_FLOW_PROJECT_ROOT=str(directory),
               DEER_FLOW_CONFIG_PATH=str(config_path), PYTHONPATH=str(ROOT), PYTHON_DOTENV_DISABLED="1",
               DEER_FLOW_AUTH_DISABLED="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
               TEMP=str(directory / "tmp"), TMP=str(directory / "tmp"), HOME=str(directory / "home"),
               USERPROFILE=str(directory / "home"), APPDATA=str(directory / "home"), LOCALAPPDATA=str(directory / "home"),
               HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", LANGSMITH_TRACING="false",
               OTEL_SDK_DISABLED="true", DO_NOT_TRACK="1")
    return env


def claim(kernel, directory, *, dedicated_job=False, model=MODEL, prompt=PROMPT, fixture_tools=()):
    identity = {"harness": "workflow_worker", "provider_session_id": directory.name, "agent_id": "cancel-probe"}
    cap = post(kernel, "/api/v2/host/capabilities", {
        "identity": identity, "model": model, "tools": [*fixture_tools, *(["deerflow.dedicated_windows_job"] if dedicated_job else [])],
        "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE",
        "cancel": "UNVERIFIED", "resume": "UNVERIFIED", "events": "PARTIAL", "workspace": str(directory),
        "permission_coverage": "PARTIAL", "permission_gaps": ["Dedicated gateway runs the synthetic wait fixture."],
        "source_refs": ["scripts/master_deerflow_cancel_probe.py", "scripts/deerflow_cancel_wait.py"]})
    project = post(kernel, "/api/v1/projects", {"title": "Run lifecycle verification", "goal": prompt})
    plan = post(kernel, "/api/v1/projects/" + project["project_id"] + "/plan", {
        "tasks": [{"title": "Synthetic Run lifecycle", "description": prompt, "permissions": ["deerflow"]}]})
    task, = plan["tasks"]
    # The grant belongs solely to this fresh fixture Kernel and its offline model.
    action = {"capability": "deerflow", "resource_path": f"deerflow/{task['task_id']}", "actions": ["run"],
              "environment": "local", "params": {"model_name": model, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}}
    decision = post(kernel, "/api/v1/decisions", {"project_id": project["project_id"], "requested_action": action,
                    "reason": "Synthetic fixture authority. Only the offline wait model."})
    post(kernel, f"/api/v1/decisions/{decision['decision_id']}/approve", {"approved_action": action})
    post(kernel, "/api/v1/permissions/grants", {"node_id": task["node_id"], "decision_id": decision["decision_id"]})
    return post(kernel, "/api/v2/host/tasks/" + task["task_id"] + "/claim",
                {"idempotency_key": "cancel-probe-claim", "capability_id": cap["capability_id"], "identity": identity})


def wait_receipt(path, threads, attempt, run_id):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        status = threads.get_run(attempt, run_id)["status"]
        if status in ("error", "success", "timeout"):
            raise RuntimeError(f"Run reached {status} before publishing {path.name}.")
        time.sleep(0.1)
    raise TimeoutError(f"Timed out waiting for {path.name}.")


def resource_released(port):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
            return True
        except OSError as exc:
            if exc.errno in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                return False
            raise


def assert_no_model_output(threads, attempt, run_id):
    rows = threads._request("GET", f"/api/threads/{attempt}/runs/{run_id}/messages?limit=16")["data"]
    if any(row["run_id"] != run_id or row["thread_id"] != attempt for row in rows):
        raise ValueError("Message ownership differs from the cancelled Run.")
    if any(row["event_type"] == "llm.ai.response" for row in rows):
        raise ValueError("Cancelled model produced a response.")


def run():
    directory = Path(tempfile.mkdtemp(prefix="deerflow-cancel-", dir=ROOT / ".tools"))
    home = directory / "home"
    env = prepare_gateway(directory)
    with kernel_api(directory) as kernel:
        order = claim(kernel, directory)
        attempt = order["attempt_id"]
        with gateway(directory, 1, env) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            run_id = worker.start(order)["run_id"]
            initial = kernel.get(f"/api/v1/attempts/{attempt}").json()
            authority = kernel.get("/api/v1/permissions/grants/" + initial["deerflow_grant_id"]).json()
            pinned = authority["node_id"] == order["node_id"] and authority["project_id"] == order["project_id"]
            assert pinned
            waiting = wait_receipt(home / "waiting.json", threads, attempt, run_id)
            before = worker.poll(order, run_id)["status"]
            events_url = f"/api/v1/projects/{order['project_id']}/events?limit=1000"
            def observed_events(kind):
                page = kernel.get(events_url)
                page.raise_for_status()
                return [item["payload"] for item in page.json()["items"]
                        if item["event_type"] == kind and item["payload"]["attempt_id"] == attempt]
            running = observed_events("DEERFLOW_RUN_STATE")
            first = observed_events("DEERFLOW_RUN_EVENT")
            assert running[-1]["status"] == "running"
            occupied = not resource_released(waiting["port"])
            assert before == "running" and occupied

            terminal = worker.cancel(order, run_id)
            fence = kernel.get(f"/api/v1/attempts/{attempt}").json()
            assert fence["status"] == "CANCELLED" and fence["fencing_token"] != order["fencing_token"]
            status = fence["deerflow_cancellation"]["cancel_http"]
            cleanup = wait_receipt(home / "cleanup.json", threads, attempt, run_id)
            assert cleanup == {"cancelled": True, "child_pid": waiting["child_pid"], "child_exit": 0}
            closed = resource_released(waiting["port"])
            assert closed
            assert terminal["status"] == "interrupted"
            worker.record_process_cleanup(order, run_id, {"pid": cleanup["child_pid"],
                                          "exit_code": cleanup["child_exit"], "released_udp_port": waiting["port"]})
            (home / "release-wait").touch(exist_ok=False)
            assert_no_model_output(threads, attempt, run_id)
            late = kernel.post("/api/v2/host/results", json={
                **{key: order[key] for key in ("attempt_id", "identity", "lease_id", "fencing_token")},
                "idempotency_key": "late-synthetic-result", "trace_id": run_id, "status": "SUBMITTED",
                "summary": "Synthetic late result.", "artifacts": [{"name": "late.txt", "content": "late fixture"}],
                "evidence": [{"artifact_index": 0, "statement": "Synthetic late result."}]})
            assert late.status_code == 409
        with gateway(directory, 2, env) as port:
            threads = DeerFlowThreads(port)
            same_run = DeerFlowWorker(kernel, threads, MODEL).poll(order, run_id) == terminal
            replay = threads.submit_run(attempt, PROMPT, MODEL)
            assert same_run and replay == terminal
            assert_no_model_output(threads, attempt, run_id)
            events = observed_events("DEERFLOW_RUN_EVENT")
            states = observed_events("DEERFLOW_RUN_STATE")
            assert states[-1]["status"] == "interrupted"
            expected = threads.event_page(attempt, run_id, 0)
            assert expected and len(expected) < 128
            exact = events == [{"attempt_id": attempt, "run_id": run_id, **item} for item in expected]
            assert exact
        detail = kernel.get(f"/api/v1/attempts/{attempt}")
        detail.raise_for_status()
        state = detail.json()
        assert state["status"] == "CANCELLED" and not state["artifact_ids"]
        assert not any((directory / "artifacts").glob("**/*")) and not (home / "late-fixture-output").exists()
        return {"attempt_id": attempt, "run_id": run_id, "directory": str(directory),
                "grant_pinned_before_wait": pinned, "grant_id": authority["grant_id"],
                "event_count_before_cancel": len(first) + len(running), "event_count_after_restart": len(events) + len(states),
                "journal_before_cancel": len(first), "journal_after_restart": len(events),
                "observed_gateway_states": [row["status"] for row in states],
                "journal_matches_gateway_after_restart": exact,
                "model_endpoint": "local controlled wait, no provider HTTP", "before_cancel": before,
                "deerflow_cancel_http": status, "durable_run_status": terminal["status"], "kernel_status": state["status"],
                "kernel_cleanup_status": state["cleanup_status"], "kernel_stop_observation": state["deerflow_cancellation"],
                "fixture_cleanup": cleanup,
                "resource_open_before": occupied, "resource_closed_after": closed, "resource_port": waiting["port"],
                "late_kernel_http": late.status_code, "artifact_count": len(state["artifact_ids"]),
                "late_fixture_output": (home / "late-fixture-output").exists(), "same_run_after_restart": same_run,
                "idempotent_replay_status": replay["status"], "review_note": "未经人工抽验"}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False), flush=True)
