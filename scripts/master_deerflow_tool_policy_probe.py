"""Compare real model bindings on both local gateway launch paths, using two synthetic files."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.windows_job import DedicatedGatewayJob
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_artifact_probe import MODEL, NAMES, claim, prepare_files_gateway
from scripts.master_deerflow_context_probe import await_success
from scripts.master_deerflow_job_probe import ready_port
from scripts.master_deerflow_probe import BACKEND, gateway
from scripts.master_deerflow_run import kernel_api
from services.control_plane.store import Store


@contextmanager
def launch(entry, kernel, order, directory, env):
    if entry == "shared":
        with gateway(directory, 1, env) as port:
            yield port
    else:
        with DedicatedGatewayJob(kernel, order, MODEL) as owner:
            path = directory / "job-port"
            owner.start(BACKEND, path, env)
            yield ready_port(owner.job, path)


def run(entry):
    directory = Path(tempfile.mkdtemp(prefix="deerflow-files-policy-", dir=ROOT / ".tools"))
    env = prepare_files_gateway(directory)
    cfg_path = directory / "config.yaml"
    config = json.loads(cfg_path.read_text("utf8"))
    config["models"][0]["use"] = "scripts.deerflow_policy_fixture:PolicyObservingSalesModel"
    cfg_path.write_text(json.dumps(config), encoding="utf8")
    allowed = ["write_weekly_sales_fixture", "present_files"]
    declared = [*allowed, "deerflow.dedicated_windows_job"] if entry == "dedicated" else allowed
    with kernel_api(directory) as kernel:
        order, grant = claim(kernel, directory, fixture_tools=declared)
        with launch(entry, kernel, order, directory, env) as port:
            worker = DeerFlowWorker(kernel, DeerFlowThreads(port), MODEL)
            run_id = worker.start(order)["run_id"]
            await_success(worker, order, run_id)
            receipt = worker.submit_receipt(order, run_id)
            assert receipt["status"] == "SUBMITTED"
            db = Store()
            files = [db.get("artifacts", a)["name"] for a in receipt["artifact_ids"]]
            assert files == ["deerflow-run.json", *NAMES]
            return {"entry": entry, "directory": str(directory), "config_sha256": hashlib.sha256(cfg_path.read_bytes()).hexdigest(),
                    "attempt_id": order["attempt_id"], "run_id": run_id, "grant_id": grant["grant_id"],
                    "submitted": files, **json.loads((directory / "home/model-bindings.json").read_text("utf8"))}


if __name__ == "__main__":
    entries = ["shared", "dedicated"] if os.name == "nt" else ["shared"]
    results = [run(entry) for entry in entries]
    print(json.dumps({"observations": results, "profile": "controlled local official gateway",
                      "review_note": "未经人工抽验"}, ensure_ascii=False))
