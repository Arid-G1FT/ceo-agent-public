"""Run two scoped work orders through separate official Windows gateways and the production writer."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.windows_job import DedicatedGatewayJob
from adapters.executors.deerflow.worker import DeerFlowWorker
from packages.contracts.deerflow_context import digest
from scripts.master_deerflow_artifact_probe import NAMES, prepare_files_gateway
from scripts.master_deerflow_context_probe import await_success
from scripts.master_deerflow_job_probe import ready_port
from scripts.master_deerflow_manifest_probe import grant
from scripts.master_deerflow_probe import BACKEND
from scripts.master_deerflow_run import kernel_api, post
from services.control_plane.store import Store

MODEL = "offline-regional-sales"
LIMITS = {"brief.md": 512, "sales.csv": 128}
TOOLS = ["write_approved_file", "present_files"]


def run_case(region, units):
    folder = Path(tempfile.mkdtemp(prefix="deerflow-files-writer-", dir=ROOT / ".tools"))
    env = prepare_files_gateway(folder)
    config = folder / "config.yaml"
    cfg = json.loads(config.read_text("utf8"))
    cfg["models"] = [{"name": MODEL, "model": MODEL, "use": "scripts.deerflow_writer_fixture:RegionalSalesModel"}]
    cfg["tools"] = [{"name": TOOLS[0], "group": "validation", "use": "adapters.executors.deerflow.approved_files:write_approved_file"}]
    for role in cfg["authorization"]["provider"]["config"]["roles"].values():
        role["tools"]["allow"] = TOOLS
    config.write_text(json.dumps(cfg), encoding="utf8")
    with kernel_api(folder) as kernel:
        identity = {"harness": "workflow_worker", "provider_session_id": folder.name, "agent_id": "writer"}
        cap = post(kernel, "/api/v2/host/capabilities", {"identity": identity, "model": MODEL, "tools": [*TOOLS, "deerflow.dedicated_windows_job"],
               "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED",
               "events": "PARTIAL", "workspace": str(folder), "permission_coverage": "PARTIAL",
               "permission_gaps": ["Local supervised gateway; policy restricted to two named tools."],
               "source_refs": ["scripts/master_deerflow_writer_probe.py"]})
        project = post(kernel, "/api/v1/projects", {"title": "Synthetic regional sales", "goal": "Write a report."})
        pid = project["project_id"]
        description = f"REGION={region}; UNITS={units}. Create and present the regional brief and CSV."
        task, = post(kernel, f"/api/v1/projects/{pid}/plan", {"tasks": [{"title": "Regional report", "description": description,
              "permissions": ["deerflow"], "deerflow_output_files": NAMES, "deerflow_context": "work-order/v1",
              "deerflow_output_limits": LIMITS}]})["tasks"]
        order = post(kernel, f"/api/v2/host/tasks/{task['task_id']}/claim", {"identity": identity, "capability_id": cap["capability_id"],
                     "idempotency_key": "regional-files"})
        att = order["attempt_id"]
        manifest = order["task_input"]["deerflow_context"]
        grant_id = grant(kernel, order, "run", {"model_name": MODEL, "prompt_sha256": digest(description),
                "deerflow_output_files": NAMES, "deerflow_output_limits": LIMITS,
                "deerflow_context_version": "work-order/v1", "deerflow_context_sha256": manifest["sha256"]})
        with DedicatedGatewayJob(kernel, order, MODEL) as owner:
            port_file = folder / "job-port"
            owner.start(BACKEND, port_file, env, observe_resources=True)
            port = ready_port(owner.job, port_file)
            worker = DeerFlowWorker(kernel, DeerFlowThreads(port), MODEL)
            run = worker.start(order)["run_id"]
            owner.observe(run)
            await_success(worker, order, run)
            receipt = worker.submit_receipt(order, run)
            assert receipt["status"] == "SUBMITTED"
            lifecycle = owner.finalize(worker, run, reason="success")
        assert worker.submit_receipt(order, run) == receipt
        db = Store()
        native = sqlite3.connect((folder / "db/deerflow.db").as_uri() + "?mode=ro", uri=True)
        try:
            rows = native.execute("SELECT content FROM run_events WHERE thread_id=? AND run_id=? AND event_type='llm.ai.response' ORDER BY seq",
                                 (att, run))
            calls = [call for raw, in rows for call in json.loads(raw).get("tool_calls", [])]
        finally:
            native.close()
        assert [c["name"] for c in calls] == ["write_approved_file", "write_approved_file", "present_files"]
        outputs = {}
        for aid, call in zip(receipt["artifact_ids"][1:], calls[:2], strict=True):
            artifact = db.get("artifacts", aid)
            content = call["args"]["content"].encode("utf8")
            sha = hashlib.sha256(content).hexdigest()
            path = Path(artifact["storage_path"]).resolve()
            output = folder / "home/users/default/threads" / att / "user-data/outputs" / artifact["name"]
            assert path.is_relative_to(folder / "artifacts") and path.read_bytes() == output.read_bytes() == content
            assert artifact["sha256"] == sha and artifact["name"] == call["args"]["name"]
            assert region.encode() in content and str(units).encode() in content
            outputs[artifact["name"]] = {"sha256": sha, "bytes": len(content), "type": artifact["content_type"]}
        assert set(outputs) == set(NAMES)
        return {"directory": str(folder), "attempt_id": att, "run_id": run, "grant_id": grant_id, "job_id": owner.job.job_id,
                "context_sha256": manifest["sha256"], "region": region, "units": units, "outputs": outputs,
                "kernel_status": receipt["status"], "same_receipt_after_gateway_closed": True, "lifecycle_receipt": lifecycle}


if __name__ == "__main__":
    cases = [run_case("North", 3), run_case("South", 17)]
    assert all(cases[0]["outputs"][name]["sha256"] != cases[1]["outputs"][name]["sha256"] for name in NAMES)
    print(json.dumps({"cases": cases, "model": MODEL, "external_model_requests": 0, "review_note": "未经人工抽验"}, ensure_ascii=False))
