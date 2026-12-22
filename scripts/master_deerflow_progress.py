"""Create or run one locally supervised, real DeepSeek progress brief. Local receipts omit credentials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.artifacts import collect_outputs
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.windows_job import DedicatedGatewayJob
from adapters.executors.deerflow.worker import DeerFlowWorker
from packages.contracts.deerflow_context import digest, dispatch_prompt
from scripts.deerflow_progress_contract import LIMITS, NAMES, TASK, validate_outputs
from scripts.master_deerflow_job_probe import ready_port
from scripts.master_deerflow_probe import BACKEND
from scripts.master_deerflow_run import MODEL, configure_child, gateway_config, kernel_api, live_limits, post, reconcile_run
from services.control_plane.store import Store


def write_once(path, value):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def totals():
    out = {"requests": 0, "tokens": 0, "reserved_tokens": 0, "pending": 0}
    for name in ("real-usage-ledger.json", "real-parallel-usage-ledger.json"):
        book = json.loads((ROOT / "data" / name).read_text("utf8"))
        out["requests"] += book["request_count"]
        out["tokens"] += book["total_tokens"]
        out["reserved_tokens"] += book["reserved_tokens"]
        out["pending"] += sum(r.get("reconciliation_status") == "PENDING" for r in book["records"])
    return out


def prepare():
    directory = Path(tempfile.mkdtemp(prefix="deerflow-progress-", dir=ROOT / ".tools"))
    for name in ("home", "skills", "tmp", "db"):
        (directory / name).mkdir()
    profile = gateway_config(directory)
    profile["models"][0].update(use="scripts.deerflow_progress_model:PublicProgressDeepSeek", max_tokens=1600)
    profile["tools"] = [{"name": "write_approved_file", "group": "progress",
                         "use": "adapters.executors.deerflow.approved_files:write_approved_file"}]
    profile["tool_groups"] = [{"name": "progress"}]
    model_tools = ["write_approved_file", "present_files"]
    for role in profile["authorization"]["provider"]["config"]["roles"].values():
        role["tools"]["allow"] = model_tools
    write_once(directory / "config.yaml", profile)
    identity = {"harness": "workflow_worker", "agent_id": "progress-brief-worker", "provider_session_id": str(uuid4())}
    with kernel_api(directory) as kernel:
        capability = post(kernel, "/api/v2/host/capabilities", {"identity": identity, "model": MODEL,
                "tools": [*model_tools, "deerflow.dedicated_windows_job"],
                "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED",
                "events": "PARTIAL", "workspace": str(directory), "permission_coverage": "PARTIAL",
                "permission_gaps": ["Restricted local gateway for the approved report work order."],
                "source_refs": ["scripts/master_deerflow_progress.py"]})
        project = post(kernel, "/api/v1/projects", {"title": "项目进度简报", "goal": "交付已脱敏的中文简报和结构化状态表。"})
        plan = post(kernel, f"/api/v2/host/projects/{project['project_id']}/plan", {
            "nodes": [{"key": "writer", "title": "进度记录", "profile": "workflow_worker",
                       "mission": "依据五项已提供的事实制作进度简报。", "reason": "项目进度报告",
                       "permissions": ["deerflow"], "acceptance": ["形成人工可复核的两份文件。"]}],
            "tasks": [{"key": "brief", "node": "writer", "title": "生成进度简报", "description": TASK,
                       "deerflow_context": "work-order/v1", "deerflow_output_files": NAMES,
                       "deerflow_output_limits": LIMITS}]})
        task, = plan["tasks"]
        if task.get("deerflow_output_limits") != LIMITS:
            raise RuntimeError("Kernel did not preserve the approved file limits")
        claim = {"identity": identity, "capability_id": capability["capability_id"],
                 "idempotency_key": "public-progress-v1", "lease_seconds": 1800}
        write_once(directory / "dispatch.json", {"task_id": task["task_id"], "claim": claim,
                                                 "config_sha256": hashlib.sha256((directory / "config.yaml").read_bytes()).hexdigest()})
    print(json.dumps({"prepared": str(directory), "budget": totals(), "external_requests": 0,
                      "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)


def execute(directory):
    if directory.resolve().parent != ROOT / ".tools" or not directory.name.startswith("deerflow-progress-"):
        raise ValueError("Expected this project's prepared work directory")
    start = totals()
    limits = live_limits()
    if start["reserved_tokens"] or start["pending"] or start["requests"] >= int(limits["CEO_AGENT_MAX_REQUESTS"]):
        raise RuntimeError("Request budget is exhausted or requires reconciliation")
    state = json.loads((directory / "dispatch.json").read_text("utf8"))
    if state["config_sha256"] != hashlib.sha256((directory / "config.yaml").read_bytes()).hexdigest():
        raise RuntimeError("Prepared gateway profile changed")
    write_once(directory / "execution-start.json", {"budget": start, "limits": limits})
    with kernel_api(directory) as kernel:
        order = post(kernel, f"/api/v2/host/tasks/{state['task_id']}/claim", state["claim"])
        aid = order["attempt_id"]; task = order["task_input"]; frozen = task["deerflow_context"]
        if task["description"] != TASK or task["deerflow_output_files"] != NAMES or task["deerflow_output_limits"] != LIMITS:
            raise RuntimeError("Granted task changed")
        params = {"model_name": MODEL, "prompt_sha256": digest(TASK), "deerflow_output_files": NAMES,
                  "deerflow_output_limits": LIMITS, "deerflow_context_sha256": frozen["sha256"],
                  "deerflow_context_version": "work-order/v1"}
        action = {"capability": "deerflow", "resource_path": "deerflow/" + order["task_id"],
                  "actions": ["run"], "environment": "local", "params": params}
        dec = post(kernel, "/api/v1/decisions", {"project_id": order["project_id"], "requested_action": action})
        post(kernel, f"/api/v1/decisions/{dec['decision_id']}/approve", {"approved_action": action})
        grant = post(kernel, "/api/v1/permissions/grants", {"node_id": order["node_id"], "decision_id": dec["decision_id"]})
        wire = dispatch_prompt(task, grant["grant_id"])
        configure_child(directory, aid)
        os.environ["CEO_PROGRESS_WIRE_SHA256"] = digest(wire)
        os.environ["CEO_AGENT_MAX_REQUESTS"] = str(min(int(limits["CEO_AGENT_MAX_REQUESTS"]), start["requests"] + 6))
        owner_path = directory / "job-port"
        with DedicatedGatewayJob(kernel, order, MODEL) as owner:
            owner.start(BACKEND, owner_path, None, observe_resources=True)
            threads = DeerFlowThreads(ready_port(owner.job, owner_path))
            worker = DeerFlowWorker(kernel, threads, MODEL)
            run = worker.start(order)
            rid = run["run_id"]
            write_once(directory / "run-binding.json", {"project": order["project_id"], "task": order["task_id"],
                       "attempt": aid, "run": rid, "grant": grant["grant_id"], "decision": dec["decision_id"],
                       "job": owner.job.job_id, "work_order_version": "work-order/v1", "limits": LIMITS})
            owner.observe(rid)
            owner.arm_deadline(rid, 300_000)
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                run = worker.poll(order, rid)
                if run["status"] not in ("pending", "running"):
                    break
                time.sleep(0.35)
            else:
                owner.expire_deadline(worker, rid)
                write_once(directory / "lifecycle.json", owner.finalize(worker, rid, reason="deadline"))
                raise TimeoutError("Progress worker exceeded its authorized execution window")
            print(json.dumps({"run": rid, "gateway": run["status"], "budget": totals()}), flush=True)
            if run["status"] != "success":
                if run["status"] in ("error", "timeout"):
                    failed = worker.submit_receipt(order, rid)
                    assert failed["status"] == "FAILED" and not failed["artifact_ids"]
                    reason = "upstream_timeout" if run["status"] == "timeout" else "error"
                else:
                    worker.cancel(order, rid)
                    reason = "cancel"
                write_once(directory / "lifecycle.json", owner.finalize(worker, rid, reason=reason))
                raise RuntimeError("Gateway did not complete the approved progress Run")
            outputs = collect_outputs(threads, run, NAMES)
            text = {a["name"]: a["content"] for a, _ in outputs}
            validate_outputs(text["brief.md"], text["progress.csv"])
            if threads.get_run(aid, rid) != run or worker.start(order)["run_id"] != rid:
                raise RuntimeError("Idempotent readback did not find the original Run")
            book = json.loads((ROOT / "data/real-usage-ledger.json").read_text("utf8"))
            rows = [row for row in book["records"] if row["attempt_id"] == aid]
            actual = reconcile_run(run, rows, aid)
            submitted = worker.submit_receipt(order, rid)
            assert submitted["status"] == "SUBMITTED" and worker.submit_receipt(order, rid) == submitted
            lifecycle = owner.finalize(worker, rid, reason="success")
            write_once(directory / "lifecycle.json", lifecycle)
            artifacts = []
            for key in submitted["artifact_ids"]:
                a = Store().get("artifacts", key)
                source = Path(a["storage_path"]).resolve()
                if not source.is_relative_to(directory / "artifacts") or a["sha256"] != hashlib.sha256(source.read_bytes()).hexdigest():
                    raise RuntimeError("Stored file digest mismatch")
                artifacts.append({"id": key, "name": a["name"], "sha256": a["sha256"], "path": str(source.relative_to(ROOT))})
            end = totals()
            if (len(rows) != end["requests"] - start["requests"] or actual["total_tokens"] != end["tokens"] - start["tokens"]
                    or end["reserved_tokens"] or end["pending"]):
                raise RuntimeError("Aggregate books differ from the scoped Run")
            audit = directory / "home/outbound-public.jsonl"
            assert len(audit.read_text("utf8").splitlines()) == len(rows)
            proof = {"directory": str(directory), "project": order["project_id"], "task": order["task_id"], "attempt": aid,
                     "run": rid, "job": owner.job.job_id, "dispatch_grant": grant["grant_id"], "decision": dec["decision_id"],
                     "model": MODEL, "profile_sha256": state["config_sha256"], "snapshot_sha256": frozen["sha256"],
                     "wire_sha256": digest(wire), "public_requests_sha256": hashlib.sha256(audit.read_bytes()).hexdigest(),
                     "budget_before": start, "budget_after": end, "requests": len(rows), **actual,
                     "usage_receipts": [{k:r[k] for k in ("receipt_id","request_number","reserved_tokens","input_tokens",
                          "output_tokens","tokens","http_status","reconciliation_status")} for r in rows],
                     "cash_reconciliation_status": "PROVIDER_STATEMENT_UNVERIFIED",
                     "result": submitted["status"], "evidence_ids": submitted["evidence_ids"], "artifacts": artifacts,
                     "same_run_replayed": True, "lifecycle": lifecycle, "review_note": "未经人工抽验"}
            write_once(directory / "verified.json", proof)
            print(json.dumps(proof, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("directory", type=Path, nargs="?")
    args = parser.parse_args()
    if args.action == "prepare" and args.directory is None:
        prepare()
    elif args.action == "run" and args.directory:
        execute(args.directory.resolve())
    else:
        parser.error("expected prepare or run with a prepared directory")
