"""Exercise real Windows Job accounting on a dedicated official DeerFlow gateway."""
import errno
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.windows_job import DedicatedGatewayJob
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_cancel_probe import MODEL, claim, prepare_gateway, resource_released, wait_receipt
from scripts.master_deerflow_probe import BACKEND, get
from scripts.master_deerflow_run import kernel_api


def ready_port(job, port_file):
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        if not job.accounting()["active"]:
            raise RuntimeError(f"Dedicated gateway stopped during startup: {port_file}")
        try:
            port = int(port_file.read_text(encoding="ascii"))
            ready = get(port, "/health/ready")
        except (FileNotFoundError, ValueError, ConnectionError, TimeoutError):
            time.sleep(0.1)
            continue
        assert ready["database"] == ready["checkpointer"] == "ok", ready
        return port
    raise TimeoutError(f"Dedicated gateway did not become ready: {port_file}")


def run_scenario(record_live):
    directory = Path(tempfile.mkdtemp(prefix="deerflow-windows-job-", dir=ROOT / ".tools"))
    port_file = directory / "job-port"
    env = prepare_gateway(directory)
    with kernel_api(directory) as kernel:
        order = claim(kernel, directory, dedicated_job=True)
        attempt_id = order["attempt_id"]
        attempt_url = f"/api/v1/attempts/{attempt_id}"
        with DedicatedGatewayJob(kernel, order, MODEL) as owner:
            _, registration = owner.register()
            attempt = kernel.get(attempt_url).json()
            registered_before = (attempt["deerflow_job"] == registration and registration["state"] == "REGISTERED"
                                 and registration["grant_id"] == attempt["deerflow_grant_id"]
                                 and not attempt.get("deerflow_run_id") and owner.job.root_pid is None
                                 and owner.job.accounting() == {"active": 0, "total": 0})
            assert registered_before
            root_pid = owner.start(BACKEND, port_file, env)
            port = ready_port(owner.job, port_file)
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            run_id = worker.start(order)["run_id"]
            waiting = wait_receipt(directory / "home/waiting.json", threads, attempt_id, run_id)
            members = owner.job.members()
            assert root_pid in members and waiting["child_pid"] in members
            assert not resource_released(waiting["port"])
            stats = owner.job.accounting()
            assert stats["active"] >= 2
            payload = {**owner.fence, "job_id": owner.job.job_id, "run_id": run_id}
            if record_live:
                recorded = owner.observe(run_id)
                assert recorded["live"]["root_pid"] == root_pid and recorded["live"]["active"] >= 2
                wrong = kernel.post(owner.prefix + "/live", json={**payload, **stats, "root_pid": root_pid,
                                    "root_member": True, "job_id": str(uuid4())})
                assert wrong.status_code == 409
                try:
                    owner.cleanup(run_id)
                except ValueError:
                    assert owner.job.accounting()["active"] >= 2
                else:
                    raise AssertionError("Premature cleanup accepted")
            terminal = worker.cancel(order, run_id)
            status = kernel.get(attempt_url).json()
            assert status["status"] == "CANCELLED" and status["deerflow_cancellation"]["cancel_http"] == 204
            assert terminal["status"] == "interrupted"
            cleanup = wait_receipt(directory / "home/cleanup.json", threads, attempt_id, run_id)
            assert cleanup == {"cancelled": True, "child_pid": waiting["child_pid"], "child_exit": 0}
            before = owner.job.accounting()
            assert before["active"] >= 1
            if not record_live:
                rejected = kernel.post(owner.prefix + "/cleanup", json={**payload, "active_after": 0, "total": before["total"]})
                assert rejected.status_code == 409
                assert kernel.get(attempt_url).json()["deerflow_job"]["state"] == "REGISTERED"
                return {"attempt_id": attempt_id, "run_id": run_id, "http": rejected.status_code,
                        "live_processes_after_rejection": owner.job.accounting()["active"]}
            receipt = owner.cleanup(run_id)
            after = owner.job.accounting()
            assert after["active"] == 0 and owner.job.members() == []
            with socket.socket() as probe:
                closed_tcp = probe.connect_ex(("127.0.0.1", port)) in (errno.ECONNREFUSED, 10061)
            closed_udp = resource_released(waiting["port"])
            assert closed_tcp and closed_udp
            replay = kernel.post(owner.prefix + "/cleanup", json={**payload, "active_after": 0, "total": after["total"]})
            replay.raise_for_status()
            replay_matches = receipt == replay.json() == owner.cleanup(run_id)
            assert replay_matches
            conflict = kernel.post(owner.prefix + "/cleanup", json={**payload, "active_after": 0, "total": after["total"] + 1})
            assert conflict.status_code == 409
            state = kernel.get(attempt_url).json()
            assert state["deerflow_job"] == receipt
            return {"attempt_id": attempt_id, "run_id": run_id, "job_id": owner.job.job_id,
                    "grant_id": registration["grant_id"], "directory": str(directory),
                    "registration_preceded_launch": registered_before, "live_count": recorded["live"]["active"],
                    "root_pid": root_pid, "child_pid": waiting["child_pid"], "root_pid_in_job": root_pid in members,
                    "child_pid_in_job": waiting["child_pid"] in members, "live_members": members,
                    "cancel_http": state["deerflow_cancellation"]["cancel_http"], "gateway_status": terminal["status"],
                    "active_before_termination": before["active"], "active_after_termination": after["active"],
                    "total_processes": after["total"], "gateway_port": port, "child_port": waiting["port"],
                    "gateway_port_released": closed_tcp, "child_port_released": closed_udp,
                    "wrong_job_rejected": wrong.status_code == 409, "replay_matches": replay_matches,
                    "cleanup_digest": receipt["cleanup_digest"], "kernel_status": state["status"],
                    "cleanup_status": state["cleanup_status"], "non_process_resources": receipt["non_process_resources"],
                    "process_cleanup_status": receipt["process_cleanup_status"], "review_note": "未经人工抽验"}


if __name__ == "__main__":
    proof = run_scenario(record_live=True)
    negative = run_scenario(record_live=False)
    proof.update(missing_live_receipt_rejected=negative["http"] == 409, missing_live_scenario=negative)
    print(json.dumps(proof, ensure_ascii=False), flush=True)
