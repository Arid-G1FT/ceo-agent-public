"""Run a real pinned local gateway with an offline graph producing two ordinary output files."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_cancel_probe import prepare_gateway
from scripts.master_deerflow_probe import gateway
from scripts.master_deerflow_run import kernel_api, post
from services.control_plane.store import Store


MODEL = "offline-weekly-sales"
NAMES = ["brief.md", "sales.csv"]
PROMPT = "Write the synthetic weekly sales brief and its CSV totals."


def claim(kernel, directory, *, prompt=PROMPT, fixture_tools=None):
    identity = {"harness": "workflow_worker", "provider_session_id": directory.name, "agent_id": "sales-probe"}
    cap = post(kernel, "/api/v2/host/capabilities", {"identity": identity, "model": MODEL,
        "tools": fixture_tools or ["write_weekly_sales_fixture", "present_files"], "sessions": "UNVERIFIED",
        "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED", "events": "PARTIAL",
        "workspace": str(directory), "permission_coverage": "PARTIAL", "permission_gaps": ["Offline graph fixture."],
        "source_refs": ["scripts/master_deerflow_artifact_probe.py"]})
    project = post(kernel, "/api/v1/projects", {"title": "Synthetic weekly sales", "goal": prompt})
    plan = post(kernel, f"/api/v1/projects/{project['project_id']}/plan", {"tasks": [
        {"title": "Deliver weekly sales", "description": prompt, "permissions": ["deerflow"], "deerflow_output_files": NAMES}]})
    task, = plan["tasks"]
    params = {"model_name": MODEL, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "deerflow_output_files": NAMES}
    action = {"capability": "deerflow", "resource_path": "deerflow/" + task["task_id"], "actions": ["run"], "params": params}
    decision = post(kernel, "/api/v1/decisions", {"project_id": project["project_id"], "requested_action": action})
    post(kernel, f"/api/v1/decisions/{decision['decision_id']}/approve", {"approved_action": action})
    grant = post(kernel, "/api/v1/permissions/grants", {"node_id": task["node_id"], "decision_id": decision["decision_id"]})
    order = post(kernel, f"/api/v2/host/tasks/{task['task_id']}/claim", {"identity": identity,
                 "capability_id": cap["capability_id"], "idempotency_key": "weekly-sales-files"})
    return order, grant


def prepare_files_gateway(directory, model_class="WeeklySalesModel"):
    env = prepare_gateway(directory)
    config_path = directory / "config.yaml"
    config = json.loads(config_path.read_text("utf8"))
    tools = ["write_weekly_sales_fixture", "present_files"]
    config.update(models=[{"name": MODEL, "model": MODEL, "use": "scripts.deerflow_business_fixture:" + model_class}],
                  tools=[{"name": tools[0], "group": "validation", "use": "scripts.deerflow_business_fixture:" + tools[0]}],
                  tool_groups=[{"name": "validation"}])
    for role in config["authorization"]["provider"]["config"]["roles"].values():
        role["tools"]["allow"] = tools
    config_path.write_text(json.dumps(config), encoding="utf8")
    return env


def run():
    directory = Path(tempfile.mkdtemp(prefix="deerflow-files-", dir=ROOT / ".tools"))
    env = prepare_files_gateway(directory)
    with kernel_api(directory) as kernel:
        order, grant = claim(kernel, directory)
        att = order["attempt_id"]
        with gateway(directory, 1, env) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            run_id = worker.start(order)["run_id"]
            deadline = time.monotonic() + 60
            while True:
                state = worker.poll(order, run_id)["status"]
                if state == "success":
                    break
                if state in ("error", "timeout", "interrupted") or time.monotonic() >= deadline:
                    raise RuntimeError("Gateway business fixture ended: " + state)
                time.sleep(.25)
            receipt = worker.submit_receipt(order, run_id)
        # Re-submit with the original gateway already stopped.
        assert worker.submit_receipt(order, run_id) == receipt
        db = Store()
        outputs = [db.get("artifacts", i) for i in receipt["artifact_ids"]]
        assert [a["name"] for a in outputs] == ["deerflow-run.json", *NAMES]
        seen = {db.get("evidence", i)["artifact_id"] for i in receipt["evidence_ids"]}
        assert seen == set(receipt["artifact_ids"])
        verified = []
        for a in outputs[1:]:
            path = Path(a["storage_path"]).resolve()
            assert path.is_relative_to(directory / "artifacts") and a["attempt_id"] == att
            raw = path.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == a["sha256"] and raw.decode("utf8")
            verified.append({k: a[k] for k in ("artifact_id", "name", "sha256", "content_type")} | {"bytes": len(raw)})
        return {"attempt_id": att, "run_id": run_id, "grant_id": grant["grant_id"], "directory": str(directory),
                "gateway_status": state, "kernel_status": receipt["status"], "review_note": "未经人工抽验",
                "evidence_count": len(seen), "business_files": verified, "gateway_offline_replay": True,
                "model": MODEL, "external_provider_http_requests": 0}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
