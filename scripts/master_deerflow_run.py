"""Run the Kernel and the pinned gateway against one synthetic, explicitly authorized task."""
import argparse
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MODEL = "deepseek-v4-pro"
MARKER = "DF_SAMPLE_7341"
PROMPT = f"Reply with exactly {MARKER}. Use plain text. This is a synthetic acceptance task."
TOOL = "lookup_synthetic_record"
TOOL_PROMPT = ("Use lookup_synthetic_record with integer record_id 7. After receiving its result, "
               "reply with exactly the returned marker, without quotes or commentary.")


def gateway_config(directory, tool_round=False):
    restrictions = {"tools": {"allow": [TOOL] if tool_round else []}, "skills": {"allow": []},
                    "mcp_servers": {"allow": []}, "sandbox": {"allow": False},
                    "plugin_actions": {"allow": []}, "plugin_management": {"allow": []}}
    return {
        "config_version": 67, "models": [{
            "name": MODEL, "model": MODEL, "api_base": "https://api.deepseek.com",
            "use": "adapters.executors.deerflow.metered_deepseek:MeteredChatDeepSeek",
            "max_tokens": 128, "max_retries": 0, "timeout": 50.0,
            "extra_body": {"thinking": {"type": "disabled"}},
        }], "tools": [{"name": TOOL, "group": "validation",
                       "use": f"adapters.executors.deerflow.validation_tool:{TOOL}"}] if tool_round else [],
        "tool_groups": [{"name": "validation"}] if tool_round else [],
        "run_events": {"backend": "db", "track_token_usage": True},
        "authorization": {"enabled": True, "fail_closed": True, "default_role": "user", "provider": {
            "use": "deerflow.authz.rbac:RbacAuthorizationProvider",
            "config": {"roles": {"user": restrictions, "admin": restrictions}}}},
        "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider", "allow_host_bash": False},
        "memory": {"enabled": False, "manager_class": "noop"}, "title": {"enabled": False},
        "skills": {"path": str(directory / "skills")}, "database": {
            "backend": "sqlite", "sqlite_dir": str(directory / "db")},
        "recursion_limit": 64, "max_recursion_limit": 64,
    }


# configure_child replaces the process environment permanently. Track the
# transition itself, since live gateway flags can already exist on entry.
_child_generation = 0


@contextmanager
def kernel_api(directory):
    from fastapi.testclient import TestClient

    storage = {
        "CEO_AGENT_DB_BACKEND": "sqlite",
        "CEO_AGENT_DB": str(directory / "kernel.sqlite3"),
        "CEO_AGENT_ARTIFACTS": str(directory / "artifacts"),
        "CEO_AGENT_BACKUPS": str(directory / "backups"),
        "CEO_AGENT_WORKSPACES": str(directory / "workspaces"),
    }
    # A temporary evaluation instance must never publish an owner runtime.
    disabled = ("CEO_AGENT_DB_EXISTING_ONLY", "CEO_AGENT_OWNER_RETURN_RECEIPTS")
    generation = _child_generation
    previous = {key: os.environ.get(key) for key in (*storage, *disabled)}
    try:
        os.environ.update(storage)
        for key in disabled:
            os.environ.pop(key, None)
        from services.control_plane.main import create_app

        with TestClient(create_app(), base_url="http://127.0.0.1") as client:
            yield client
    finally:
        if generation == _child_generation:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def post(kernel, path, body):
    response = kernel.post(path, json=body)
    response.raise_for_status()
    return response.json()


def prepare(tool_round=False):
    thread = os.environ["CODEX_THREAD_ID"]
    directory = Path(tempfile.mkdtemp(prefix="deerflow-kernel-", dir=ROOT / ".tools"))
    for name in ("home", "skills", "tmp", "db"):
        (directory / name).mkdir()
    prompt = TOOL_PROMPT if tool_round else PROMPT
    if tool_round:
        marker = f"DF_SAMPLE_{secrets.randbelow(10**12):012d}"
        (directory / "home/validation-record-7.txt").write_text(marker, encoding="ascii")
    (directory / "config.yaml").write_text(json.dumps(gateway_config(directory, tool_round)), encoding="utf-8")
    with kernel_api(directory) as kernel:
        identity = {"harness": "workflow_worker", "provider_session_id": directory.name, "agent_id": "deerflow-local-worker"}
        cap = post(kernel, "/api/v2/host/capabilities", {
            "identity": identity, "model": MODEL, "tools": ["deerflow.run"], "sessions": "SUPPORTED",
            "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED", "events": "PARTIAL",
            "workspace": str(directory), "permission_coverage": "PARTIAL",
            "permission_gaps": ["Local gateway models and native tools run outside the Kernel process."],
            "source_refs": ["scripts/master_deerflow_run.py",
                            "evidence/master-preflight/deerflow-deepseek-single-tool-20261118.txt"]})
        project = post(kernel, "/api/v1/projects", {"title": "DeerFlow local acceptance", "goal": prompt})
        plan = post(kernel, "/api/v1/projects/" + project["project_id"] + "/plan", {"tasks": [
            {"title": "Produce synthetic marker", "description": prompt, "permissions": ["deerflow"]}]})
        task, = plan["tasks"]
        resource = "deerflow/" + task["task_id"]
        action = {"capability": "deerflow", "resource_path": resource, "actions": ["run"], "environment": "local",
                  "params": {"model_name": MODEL, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}}
        decision = post(kernel, "/api/v1/decisions", {
            "project_id": project["project_id"], "requested_action": action,
            "reason": "One local synthetic DeerFlow Run with the explicitly requested DeepSeek provider."})
        state = {"identity": identity, "operator_session": thread, "tool_round": tool_round,
                 "capability_id": cap["capability_id"], "project_id": project["project_id"],
                 "task_id": task["task_id"], "node_id": task["node_id"], "decision_id": decision["decision_id"]}
        (directory / "work.json").write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps({"directory": str(directory), "decision_id": state["decision_id"], "decision_status": "PENDING"}))


def live_limits():
    ledger = ROOT / "data/real-usage-ledger.json"
    if Path(os.environ.get("CEO_AGENT_LEDGER", ledger)).resolve() != ledger.resolve() or not ledger.is_file():
        raise ValueError("Live verification requires the existing project ledger.")
    return {key: str(min(limit, int(os.environ.get(key, limit)))) for key, limit in (
        ("CEO_AGENT_MAX_REQUESTS", 80), ("CEO_AGENT_MAX_TOKENS", 120000))}


def configure_child(directory, attempt_id):
    # The isolated process inherits the DeepSeek binding without inspecting its value.
    global _child_generation
    limits = live_limits()
    _child_generation += 1
    keep = {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT", "DEEPSEEK_API_KEY",
            "CEO_AGENT_DB_BACKEND", "CEO_AGENT_DB", "CEO_AGENT_ARTIFACTS", "CEO_AGENT_BACKUPS",
            "CEO_AGENT_WORKSPACES"}
    for name in list(os.environ):
        if name.upper() not in keep:
            del os.environ[name]
    os.environ.update(DEER_FLOW_HOME=str(directory / "home"), DEER_FLOW_PROJECT_ROOT=str(directory),
                      DEER_FLOW_CONFIG_PATH=str(directory / "config.yaml"), DEER_FLOW_AUTH_DISABLED="1",
                      PYTHON_DOTENV_DISABLED="1", PYTHONPATH=str(ROOT), PYTHONUTF8="1",
                      HOME=str(directory / "home"), USERPROFILE=str(directory / "home"),
                      APPDATA=str(directory / "home"), LOCALAPPDATA=str(directory / "home"),
                      TMP=str(directory / "tmp"), TEMP=str(directory / "tmp"), DO_NOT_TRACK="1",
                      HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", LANGSMITH_TRACING="false",
                      OTEL_SDK_DISABLED="true", CEO_DEERFLOW_DEEPSEEK_LIVE="1", CEO_DEERFLOW_ATTEMPT_ID=attempt_id,
                      **limits)


def check_tool_exchange(port, attempt, run_id, marker):
    from scripts.master_deerflow_probe import get
    messages = get(port, f"/api/threads/{attempt}/runs/{run_id}/messages?limit=16")["data"]
    calls = {}
    for row in messages:
        if row["thread_id"] != attempt or row["run_id"] != run_id:
            raise ValueError("Message belongs to a different Run.")
        message = row["content"]
        for call in message.get("tool_calls", []):
            if call.get("name") == TOOL and call.get("args") == {"record_id": 7} and call.get("id"):
                calls[call["id"]] = row["seq"]
        if (message.get("type") == "tool" and message.get("content") == marker
                and message.get("tool_call_id") in calls and row["seq"] > calls[message["tool_call_id"]]):
            return {"tool": TOOL, "call_event": calls[message["tool_call_id"]], "result_event": row["seq"]}
    raise ValueError("Missing matching tool request and result in this Run.")


def reconcile_run(run, records, attempt):
    rows = [row for row in records if row.get("attempt_id") == attempt]
    if not rows or len(rows) != run["llm_call_count"]:
        raise ValueError("Provider request count differs from the Run.")
    if any(row.get("reconciliation_status") != "SETTLED" or row.get("http_status") != 200
           or row.get("provider") != "deepseek" or row.get("model") != MODEL
           or row.get("response_model") != MODEL for row in rows):
        raise ValueError("Unconfirmed provider usage or model identity.")
    totals = {target: sum(row[source] for row in rows) for target, source in (
        ("total_input_tokens", "input_tokens"), ("total_output_tokens", "output_tokens"), ("total_tokens", "tokens"))}
    if any(run[key] != value for key, value in totals.items()) or totals["total_tokens"] <= 0:
        raise ValueError("Provider usage differs from the Run.")
    return totals


def run_existing(directory, claim_key, recover_id):
    from adapters.executors.deerflow.threads import DeerFlowThreads
    from adapters.executors.deerflow.worker import DeerFlowWorker, read_synthetic_output
    from scripts.master_deerflow_probe import gateway

    state = json.loads((directory / "work.json").read_text(encoding="utf-8"))
    live_limits()
    if state.get("operator_session", state["identity"]["provider_session_id"]) != os.environ.get("CODEX_THREAD_ID"):
        raise RuntimeError("Task belongs to a different Codex session.")
    with kernel_api(directory) as kernel:
        decision = kernel.get("/api/v1/decisions/" + state["decision_id"]).json()
        if decision["status"] != "APPROVED":
            raise RuntimeError("Scoped Kernel decision is pending.")
        claim = {"identity": state["identity"], "capability_id": state["capability_id"],
                 "idempotency_key": claim_key, "lease_seconds": 600}
        order = post(kernel, "/api/v2/host/tasks/" + state["task_id"] + "/claim", claim)
        attempt = order["attempt_id"]
        tool_round = state.get("tool_round", False)
        marker = (directory / "home/validation-record-7.txt").read_text(encoding="ascii").strip() if tool_round else MARKER
        configure_child(directory, attempt)
        iteration = uuid4().hex
        with gateway(directory, iteration, None) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            run_id = recover_id or worker.start(order)["run_id"]
            end = time.monotonic() + 150
            while time.monotonic() < end:
                receipt = worker.poll(order, run_id)
                if receipt["status"] not in ("pending", "running"):
                    break
                time.sleep(0.5)
            else:
                worker.cancel(order, run_id)
                raise TimeoutError("The synthetic Run exceeded its deadline.")
            print(json.dumps({"run": receipt}, ensure_ascii=False), flush=True)
            if kernel.get(f"/api/v1/attempts/{attempt}").json()["status"] == "CANCELLED":
                raise RuntimeError("Kernel cancelled the work order; observed the gateway stop separately.")
            if receipt["status"] != "success":
                if receipt["status"] in ("error", "timeout", "interrupted"):
                    saved = worker.submit_receipt(order, run_id)
                    print(json.dumps({"kernel_result": saved["status"], "run_id": run_id}), flush=True)
                raise RuntimeError("DeerFlow did not produce the requested synthetic result.")
            output = read_synthetic_output(threads, attempt, run_id, marker)
            if tool_round:
                exchange = check_tool_exchange(port, attempt, run_id, marker)
                if receipt["llm_call_count"] < 2 or exchange["result_event"] >= output["seq"]:
                    raise ValueError("Missing second model turn after tool execution.")
                print(json.dumps({"tool_exchange": exchange, "answer_event": output["seq"]}), flush=True)
            records = json.loads((ROOT / "data/real-usage-ledger.json").read_text(encoding="utf-8"))["records"]
            print(json.dumps({"reconciled_run_usage": reconcile_run(receipt, records, attempt)}), flush=True)
            # Verify replay before submitting the order back to Kernel and closing the lease.
            if worker.start(order)["run_id"] != run_id:
                raise RuntimeError("Replay returned a different Run.")
            saved = worker.submit_receipt(order, run_id, expected_marker=marker)
            print(json.dumps({"kernel_artifacts": saved["artifact_ids"], "kernel_evidence": saved["evidence_ids"],
                              "attempt_id": attempt, "run_id": run_id, "review_note": "未经人工抽验"}), flush=True)
        with gateway(directory, uuid4().hex, None) as port:
            threads = DeerFlowThreads(port)
            restored = threads.get_run(attempt, run_id)
            if restored != receipt or read_synthetic_output(threads, attempt, run_id, marker) != output:
                raise RuntimeError("Recovered Run differs from original.")
            if tool_round and check_tool_exchange(port, attempt, run_id, marker) != exchange:
                raise RuntimeError("Recovered tool exchange differs from original.")
            print(json.dumps({"restored_run_id": run_id, "answer_recovered": True}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("directory", type=Path, nargs="?")
    parser.add_argument("--claim-key", default="synthetic-deerflow-claim")
    parser.add_argument("--tool-round", action="store_true", help="Prepare a two-round local lookup task.")
    parser.add_argument("--recover-run", help="Read a previously created Run without resubmitting it.")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.tool_round)
    elif args.directory and args.directory.resolve().parent == (ROOT / ".tools").resolve() and args.directory.name.startswith("deerflow-kernel-"):
        run_existing(args.directory.resolve(), args.claim_key, args.recover_run)
    else:
        parser.error("expected this project's prepared validation directory")
