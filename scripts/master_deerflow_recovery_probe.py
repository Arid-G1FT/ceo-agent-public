"""Interrupt one Worker process and recover its live official Run with another."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_artifact_probe import MODEL, NAMES, claim, prepare_files_gateway
from scripts.master_deerflow_probe import gateway
from scripts.master_deerflow_run import kernel_api
from services.control_plane.host import fingerprint
from services.control_plane.store import Store


def scoped_contract(order):
    return {key: order[key] for key in ("project_id", "attempt_id", "task_id", "node_id", "grant_refs",
            "task_input", "responsibility", "playbook", "upstream_artifacts", "permission_gaps")}


def wait_until(check, message):
    deadline = time.monotonic() + 60
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError(message)
        time.sleep(.1)


def worker_process(phase, directory, port):
    with kernel_api(directory) as kernel:
        worker = DeerFlowWorker(kernel, DeerFlowThreads(port), MODEL)
        db = Store()
        if phase == "start":
            order, _ = claim(kernel, directory)
            run = worker.start(order)
            wait_until(lambda: (directory / "home/reached").is_file(), "graph did not reach the hold point")
            assert worker.poll(order, run["run_id"])["status"] == "running"
            persisted = db.get("host_work_orders", order["attempt_id"])["order"]
            context_hash = fingerprint(scoped_contract(persisted))
            (directory / "dispatch.json").write_text(json.dumps({"task_id": order["task_id"], "identity": order["identity"],
                "capability_id": fingerprint(order["identity"]), "idempotency_key": "weekly-sales-files"}), encoding="utf8")
            # Only the controller reads the old observation. The new Worker receives no Run ID or fence.
            (directory / "before.json").write_text(json.dumps({"pid": os.getpid(), "attempt_id": order["attempt_id"],
                "run_id": run["run_id"], "status": "running", "context_sha256": context_hash}), encoding="utf8")
            os._exit(23)
        dispatch = json.loads((directory / "dispatch.json").read_text("utf8"))
        task_id = dispatch.pop("task_id")
        order, run = worker.recover(task_id, dispatch)
        assert run["status"] == "running"
        assert db.get("attempts", order.attempt_id)["reconciliation_status"] == "RECONCILED"
        context_hash = fingerprint(scoped_contract(order.model_dump(mode="json")))
        (directory / "home/release").touch(exist_ok=False)
        def complete():
            state = worker.poll(order, run["run_id"])["status"]
            if state in ("error", "timeout", "interrupted"):
                raise RuntimeError("graph ended: " + state)
            return state == "success"
        wait_until(complete, "graph did not finish")
        receipt = worker.submit_receipt(order, run["run_id"])
        assert worker.submit_receipt(order, run["run_id"]) == receipt
        assert len(db.list("attempts")) == len(db.list("host_results")) == 1
        names = [db.get("artifacts", a)["name"] for a in receipt["artifact_ids"]]
        assert names == ["deerflow-run.json", *NAMES]
        after = {"pid": os.getpid(), "attempt_id": order.attempt_id, "run_id": run["run_id"],
                 "status_on_recovery": run["status"], "context_sha256": context_hash, "status_after_release": "success",
                 "kernel_receipt": receipt["status"], "artifacts": names, "result_rows": len(db.list("host_results")),
                 "cursor": db.get("attempts", order.attempt_id)["deerflow_event_cursor"]}
        (directory / "after.json").write_text(json.dumps(after), encoding="utf8")


def run():
    directory = Path(tempfile.mkdtemp(prefix="deerflow-files-recovery-", dir=ROOT / ".tools"))
    env = prepare_files_gateway(directory, "HeldWeeklySalesModel")
    with gateway(directory, 1, env) as port:
        for phase, expected_exit in (("start", 23), ("recover", 0)):
            command = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), phase, str(directory), str(port)]
            result = subprocess.run(command, timeout=100, cwd=ROOT, env=env)
            print(json.dumps({"command": command, "exit": result.returncode}), flush=True)
            assert result.returncode == expected_exit
    before, after = [json.loads((directory / (name + ".json")).read_text("utf8")) for name in ("before", "after")]
    assert before["pid"] != after["pid"]
    for key in ("attempt_id", "run_id", "context_sha256"):
        assert before[key] == after[key]
    return {"before": before, "after": after, "directory": str(directory), "external_model_requests": 0,
            "review_note": "未经人工抽验"}


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("start", "recover"):
        worker_process(sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]))
    else:
        print(json.dumps(run(), ensure_ascii=False))
