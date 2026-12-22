"""Run real success, cancellation and Kernel deadline against dedicated official local Gateways."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.windows_job import DedicatedGatewayJob
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_cancel_probe import claim, prepare_gateway
from scripts.master_deerflow_context_probe import await_success
from scripts.master_deerflow_job_probe import ready_port
from scripts.master_deerflow_probe import BACKEND
from scripts.master_deerflow_run import kernel_api

MODEL = "offline-local-execution"
TOOL = "observe_local_execution"
PROMPT = "Observe this work order's local execution lease and wait for its terminal outcome."


def case(reason):
    folder = Path(tempfile.mkdtemp(prefix="deerflow-lifecycle-", dir=ROOT / ".tools"))
    env = prepare_gateway(folder)
    path = folder / "config.yaml"
    config = json.loads(path.read_text(encoding="utf8"))
    config["models"] = [{"name": MODEL, "model": MODEL, "use": "scripts.deerflow_lifecycle_fixture:LocalExecutionModel"}]
    config["tool_groups"] = [{"name": "validation"}]
    config["tools"] = [{"name": TOOL, "group": "validation", "use": "scripts.deerflow_lifecycle_fixture:" + TOOL}]
    for role in config["authorization"]["provider"]["config"]["roles"].values():
        role["tools"]["allow"] = [TOOL]
        role["sandbox"]["allow"] = True
    path.write_text(json.dumps(config), encoding="utf8")
    with kernel_api(folder) as kernel:
        order = claim(kernel, folder, model=MODEL, prompt=PROMPT, dedicated_job=True, fixture_tools=[TOOL])
        attempt = order["attempt_id"]
        portfile = folder / "job-port"
        with DedicatedGatewayJob(kernel, order, MODEL) as owner:
            owner.start(BACKEND, portfile, env, observe_resources=True)
            port = ready_port(owner.job, portfile)
            gateway = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, gateway, MODEL)
            run = worker.start(order)["run_id"]
            limit = time.monotonic() + 22
            while time.monotonic() < limit:
                before = gateway._request("GET", "/api/ceo-agent/resource-state")
                if before["was_bound"] and before["binding_after"] is True:
                    break
                status = gateway.get_run(attempt, run)["status"]
                if status not in ("pending", "running"):
                    raise AssertionError((folder, run, status, before))
                time.sleep(.08)
            else:
                raise TimeoutError((folder, run, before))
            live = owner.observe(run)["live"]
            target = {**owner.fence, "job_id": owner.job.job_id, "run_id": run}
            assert kernel.post(owner.prefix + "/terminal", json={**target, "reason": reason}).status_code == 409
            assert kernel.post(owner.prefix + "/terminal", json={**target, "job_id": str(uuid4()), "reason": reason}).status_code == 409
            if reason == "success":
                (folder / "home/release").touch(exist_ok=False)
                await_success(worker, order, run)
                submitted = worker.submit_receipt(order, run)
                assert submitted["status"] == "SUBMITTED"
            elif reason == "cancel":
                worker.cancel(order, run)
            else:
                deadline = owner.arm_deadline(run, 500)
                assert owner.arm_deadline(run, 500) == deadline
                assert kernel.post(owner.prefix + "/deadline/expire", json=target).status_code == 409
                time.sleep(.51)
                owner.expire_deadline(worker, run)
            terminal = gateway.get_run(attempt, run)["status"]
            receipt = owner.finalize(worker, run, reason=reason)
            repeat = owner.finalize(worker, run, reason=reason) == receipt
            if reason == "success":
                assert worker.submit_receipt(order, run) == submitted
                assert kernel.post(owner.prefix + "/result", json={**target, "marker_sha256": "f" * 64}).status_code == 409
            assert kernel.post(owner.prefix + "/finalize", json={**target, **owner.final_proof, "total": live["total"] + 300}).status_code == 409
            assert owner.job.accounting()["active"] == 0 and owner.job.members() == []
        state = kernel.get(f"/api/v1/attempts/{attempt}").json()
        grant = kernel.get("/api/v1/permissions/grants/" + receipt["grant_id"]).json()
        assert state["execution_lease_closed"] and state["lease_expires_at"] is None and grant["status"] == "REVOKED"
        assert bool(state["artifact_ids"]) == (reason == "success")
        with sqlite3.connect((folder / "db/deerflow.db").as_uri() + "?mode=ro", uri=True) as native:
            count, = native.execute("SELECT COUNT(*) FROM run_events WHERE run_id=? AND thread_id=?", (run, attempt)).fetchone()
            checkpoints, = native.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id=?", (attempt,)).fetchone()
        assert count > 0 and checkpoints > 0 and (folder / "kernel.sqlite3").is_file()
        return {"reason": reason, "gateway_status": terminal, "receipt": receipt, "repeat_same": repeat,
                "evidence_retained": True, "native_event_count": count, "checkpoints": checkpoints, "live": live, "live_lease": before,
                "post": state["deerflow_job"]["terminal_observation"], "deadline": state.get("dedicated_deadline"),
                "directory": str(folder), "gateway_port": port}


if __name__ == "__main__":
    print(json.dumps({"cases": [case(reason) for reason in ("success", "cancel", "deadline")],
                      "external_model_requests": 0, "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)
