"""Verify compaction and context isolation of two synthetic Kernel projects on an official gateway."""
import hashlib
import json
from pathlib import Path
import secrets
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_artifact_probe import MODEL, PROMPT, claim, prepare_files_gateway
from scripts.master_deerflow_probe import gateway
from scripts.master_deerflow_recovery_probe import scoped_contract, wait_until
from scripts.master_deerflow_run import kernel_api
from services.control_plane.host import fingerprint
from services.control_plane.store import Store

TOOLS = ["read_scope_marker", "write_weekly_sales_fixture", "present_files"]
COMPACT = {"force": True, "keep": {"type": "messages", "value": 1}, "model_name": MODEL}


def prepare_scoped_gateway(directory):
    env = prepare_files_gateway(directory)
    path = directory / "config.yaml"
    cfg = json.loads(path.read_text("utf8"))
    cfg["models"][0]["use"] = "scripts.deerflow_scoped_fixture:ScopedSalesModel"
    cfg["models"].append({"name": "scope-summary", "model": "scope-summary",
                          "use": "scripts.deerflow_scoped_fixture:ScopeSummaryModel"})
    cfg["tools"].append({"name": "read_scope_marker", "group": "validation",
                         "use": "scripts.deerflow_scoped_fixture:read_scope_marker"})
    cfg["summarization"] = {"enabled": True, "model_name": "scope-summary",
                            "trigger": {"type": "messages", "value": 1000}, "trim_tokens_to_summarize": None}
    # This graph adds a third tool round plus pre-/post-model summarization middleware.
    cfg.update(recursion_limit=180, max_recursion_limit=180)
    for role in cfg["authorization"]["provider"]["config"]["roles"].values():
        role["tools"]["allow"] = TOOLS
    path.write_text(json.dumps(cfg), encoding="utf8")
    return env


def verify_compaction(thread_id, own, foreign, before, after, receipt):
    summary = after["values"].get("summary_text", "")
    older, newer = (s["values"]["messages"] for s in (before, after))
    if (receipt.get("thread_id") != thread_id or receipt.get("compacted") is not True
            or receipt.get("summary_updated") is not True or not receipt.get("checkpoint_id")
            or receipt["checkpoint_id"] != after["checkpoint_id"] or before["checkpoint_id"] == after["checkpoint_id"]
            or after["parent_checkpoint_id"] != before["checkpoint_id"]):
        raise ValueError("Missing attributable compaction checkpoint")
    if (receipt["preserved_message_count"] != len(newer) or receipt["removed_message_count"] <= 0
            or receipt["removed_message_count"] + len(newer) != len(older)):
        raise ValueError("Compaction counts do not match the stored messages")
    if (own not in summary or own not in json.dumps(older) or own not in json.dumps(newer)
            or foreign in json.dumps([before["values"], after["values"]])):
        raise ValueError("Project scope or retained facts did not survive compaction")
    return {**receipt, "previous_checkpoint_id": before["checkpoint_id"],
            "summary_sha256": hashlib.sha256(summary.encode()).hexdigest(), "own_marker_in_summary_and_tail": True,
            "foreign_marker_absent": True}


def await_success(worker, order, run_id):
    def done():
        state = worker.poll(order, run_id)["status"]
        if state in ("error", "interrupted", "timeout", "waiting_for_input"):
            raise RuntimeError("unexpected end to scope validation: " + state)
        return state == "success"
    wait_until(done, "scope Run did not end")


def run():
    directory = Path(tempfile.mkdtemp(prefix="deerflow-files-context-", dir=ROOT / ".tools"))
    env = prepare_scoped_gateway(directory)
    markers = ["SCOPE_" + secrets.token_hex(8) for _ in range(2)]
    assert len(set(markers)) == 2
    with kernel_api(directory) as kernel, gateway(directory, 1, env) as port:
        threads = DeerFlowThreads(port)
        worker = DeerFlowWorker(kernel, threads, MODEL)
        db = Store()
        samples = []
        for marker in markers:
            order, grant = claim(kernel, directory, prompt=PROMPT + " Read synthetic scope " + marker, fixture_tools=TOOLS)
            run_id = worker.start(order)["run_id"]
            await_success(worker, order, run_id)
            assert worker.submit_receipt(order, run_id)["status"] == "SUBMITTED"
            samples.append((order, run_id, grant["grant_id"]))
        assert samples[0][0]["project_id"] != samples[1][0]["project_id"]
        results = []
        for index, (order, run_id, grant_id) in enumerate(samples):
            thread = order["attempt_id"]
            path = f"/api/threads/{thread}"
            original = db.get("host_work_orders", thread)["order"]
            before = threads._request("GET", path + "/state")
            receipt = threads._request("POST", path + "/compact", COMPACT)
            after = threads._request("GET", path + "/state")
            history = threads._request("POST", path + "/history", {"limit": 2})
            assert [row["checkpoint_id"] for row in history] == [after["checkpoint_id"], before["checkpoint_id"]]
            data = verify_compaction(thread, markers[index], markers[1-index], before, after, receipt)
            assert grant_id in original["grant_refs"] and original == db.get("host_work_orders", thread)["order"]
            results.append({**data, "project_id": order["project_id"], "run_id": run_id, "grant_id": grant_id,
                            "kernel_contract_sha256": fingerprint(scoped_contract(original))})
    return {"scoped_projects": results, "directory": str(directory), "external_model_requests": 0,
            "review_note": "未经人工抽验"}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
