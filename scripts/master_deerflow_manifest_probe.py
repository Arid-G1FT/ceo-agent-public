"""Verify an opt-in scoped work-order message against a real Gateway, checkpoint and summary."""
import json
from pathlib import Path
import secrets
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from scripts.master_deerflow_artifact_probe import MODEL, NAMES, PROMPT
from scripts.master_deerflow_checkpoint_probe import wait_status
from scripts.master_deerflow_context_probe import COMPACT, TOOLS, prepare_scoped_gateway, verify_compaction
from scripts.master_deerflow_probe import gateway
from scripts.master_deerflow_run import kernel_api, post
from services.control_plane.store import Store

RAW_CANARY = "LOCAL_ONLY_RAW_SYNTHETIC_UPSTREAM"
FOREIGN_GOAL = "EXCLUDED_SYNTHETIC_PROJECT_GOAL"
SUMMARY = "Synthetic northern region delivered three units. Source: the reviewed fixture."


def cap(kernel, directory, agent):
    identity = {"harness": "workflow_worker", "agent_id": agent, "provider_session_id": directory.name + "-" + agent}
    record = post(kernel, "/api/v2/host/capabilities", {"identity": identity, "model": MODEL, "tools": TOOLS,
        "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "CONTEXT_RESTORE",
        "events": "PARTIAL", "workspace": str(directory), "permission_coverage": "PARTIAL",
        "permission_gaps": ["Only the named synthetic tools are enabled."], "source_refs": ["scripts/master_deerflow_manifest_probe.py"]})
    return {"capability_id": record["capability_id"], "identity": identity, "idempotency_key": agent + "-claim"}


def fixture_plan(kernel, directory, marker):
    pid = post(kernel, "/api/v1/projects", {"title": "Context fixture", "goal": FOREIGN_GOAL,
               "constraints": ["Use the synthetic sales record only."]})["project_id"]
    plan = post(kernel, f"/api/v2/host/projects/{pid}/plan", {"nodes": [
        {"key": "source", "title": "Source", "profile": "workflow_worker", "mission": "Prepare one synthetic reference",
         "reason": "input", "permissions": []},
        {"key": "sales", "title": "Sales", "profile": "workflow_worker", "mission": "Deliver a checked regional summary",
         "reason": "downstream", "permissions": ["deerflow"], "non_goals": ["Contact customers"],
         "acceptance": ["Match the upstream units and present both files."]}],
        "tasks": [{"key": "s", "node": "source", "title": "Provide synthetic record", "description": "Local fixture source."},
                  {"key": "d", "node": "sales", "title": "Deliver regional brief", "description": f"{PROMPT} WAIT_AT_CHECKPOINT {marker}",
                   "dependencies": ["s"], "deerflow_output_files": NAMES, "deerflow_context": "work-order/v1"}]})
    source, worker_task = plan["tasks"]
    origin = post(kernel, f"/api/v2/host/tasks/{source['task_id']}/claim", cap(kernel, directory, "source-fixture"))
    protected = {k: origin[k] for k in ("attempt_id", "identity", "fencing_token", "lease_id")}
    upstream = post(kernel, "/api/v2/host/results", {**protected, "idempotency_key": "source-result", "trace_id": "source-test",
        "status": "SUBMITTED", "summary": "Synthetic inputs ready", "artifacts": [{"name": "source.txt", "content": RAW_CANARY}],
        "evidence": [{"artifact_index": 0, "statement": SUMMARY}]})
    reviewer = cap(kernel, directory, "review-protocol-fixture")
    reviewed = post(kernel, f"/api/v2/host/attempts/{origin['attempt_id']}/review", {"identity": reviewer["identity"],
        "evidence_refs": upstream["evidence_ids"], "conclusion": "PASSED", "trace_id": "fixture-review", "idempotency_key": "fixture-review"})
    assert reviewed["reviewer_type"] == "HOST_INDEPENDENT"
    credential = cap(kernel, directory, "sales-fixture")
    order = post(kernel, f"/api/v2/host/tasks/{worker_task['task_id']}/claim", credential)
    return order, credential


def grant(kernel, order, action, parameters):
    request = {"capability": "deerflow", "actions": [action], "resource_path": "deerflow/" + order["task_id"],
               "params": parameters}
    d = post(kernel, "/api/v1/decisions", {"project_id": order["project_id"], "requested_action": request})
    post(kernel, f"/api/v1/decisions/{d['decision_id']}/approve", {"approved_action": request})
    return post(kernel, "/api/v1/permissions/grants", {"decision_id": d["decision_id"], "node_id": order["node_id"]})["grant_id"]


def run():
    directory = Path(tempfile.mkdtemp(prefix="deerflow-files-manifest-", dir=ROOT / ".tools"))
    env = prepare_scoped_gateway(directory)
    config = directory / "config.yaml"
    cfg = json.loads(config.read_text("utf8"))
    cfg["models"][0]["use"] = "scripts.deerflow_scoped_fixture:ManifestSalesModel"
    config.write_text(json.dumps(cfg), encoding="utf8")
    marker = "SCOPE_" + secrets.token_hex(8)
    with kernel_api(directory) as kernel:
        order, credential = fixture_plan(kernel, directory, marker)
        task, att = order["task_input"], order["attempt_id"]
        frozen = task["deerflow_context"]
        snapshot = frozen["snapshot"]
        parent_ref, = snapshot["upstream"]
        assert parent_ref["evidence_excerpt"]["text"] == SUMMARY and parent_ref["artifacts"][0]["sha256"] == digest(RAW_CANARY)
        grant_id = grant(kernel, order, "run", {"model_name": MODEL, "prompt_sha256": digest(task["description"]),
                   "deerflow_output_files": NAMES, "deerflow_context_sha256": frozen["sha256"], "deerflow_context_version": "work-order/v1"})
        wire = dispatch_prompt(task, grant_id)
        base = f"/api/threads/{att}"
        fact_keys = ("responsibility", "authority", "upstream", "output_schema", "constraints")
        witness = digest(canonical({**{k: snapshot[k] for k in fact_keys}, "dispatch_grant_id": grant_id}))
        with gateway(directory, 1, env) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            parent = worker.start(order)["run_id"]
            wait_status(lambda: worker.poll(order, parent), "waiting_for_input")
            cp, interrupt = threads.pending_input(att)
        with gateway(directory, 2, env) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            recovered, pending = worker.recover(order["task_id"], credential)
            assert (pending["status"], pending["run_id"]) == ("waiting_for_input", parent)
            assert (cp, interrupt) == threads.pending_input(att) and recovered.task_input == task
            resume_grant = grant(kernel, order, "resume", {"parent_run_id": parent, "checkpoint_id": cp, "interrupt_id": interrupt,
                "reply_sha256": digest("continue"), "model_name": MODEL})
            child = worker.resume_checkpoint(recovered, parent, cp, interrupt, "continue")["run_id"]
            wait_status(lambda: worker.poll(recovered, child), "success")
            receipt = worker.submit_receipt(recovered, child)
            events = threads._request("GET", f"{base}/runs/{parent}/messages?limit=24")["data"]
            msg, = [row for row in events if row["event_type"] == "llm.human.input"]
            assert msg["content"]["content"] == wire and msg["thread_id"] == att and msg["run_id"] == parent
            final = threads._request("GET", f"{base}/runs/{child}/messages?limit=24")["data"]
            answer = [r for r in final if r["event_type"] == "llm.ai.response"][-1]["content"]["content"]
            before = threads._request("GET", base + "/state")
            compact = threads._request("POST", base + "/compact", COMPACT)
            after = threads._request("GET", base + "/state")
            check = verify_compaction(att, marker, RAW_CANARY, before, after, compact)
            summary = after["values"]["summary_text"]
            for tag in ("CTX_" + frozen["sha256"], "FACTS_" + witness):
                assert tag in summary and tag in answer
            assert wire in [m["content"] for m in after["values"]["messages"]]
            for forbidden in (RAW_CANARY, FOREIGN_GOAL, order["fencing_token"], order["lease_id"]):
                assert all(forbidden not in value for value in (wire, str(before["values"]), str(after["values"]), answer))
            db = Store()
            current = db.get("attempts", att)
            assert digest(wire) == current["deerflow_input_sha256"]
            assert current["deerflow_grant_id"] == grant_id and current["deerflow_continuations"][0]["grant_id"] == resume_grant
            names = [db.get("artifacts", i)["name"] for i in receipt["artifact_ids"]]
            assert names == ["deerflow-run.json", *NAMES]
            return {"directory": str(directory), "project_id": order["project_id"], "attempt_id": att, "parent_run": parent,
                    "child_run": child, "wire_sha256": digest(wire), "snapshot_sha256": frozen["sha256"], "facts_sha256": witness,
                    "facts_observed_before_interrupt_and_after_resume": True, "summary_contains_facts_digest": True,
                    "full_original_prompt_retained_after_compaction": True, "original_artifact_bytes_excluded": True,
                    "upstream_artifact": parent_ref["artifacts"][0], "upstream_evidence_id": parent_ref["evidence_excerpt"]["evidence_id"],
                    "dispatch_grant_id": grant_id, "resume_grant_id": resume_grant, "compaction": check, "files": names,
                    "receipt": receipt["status"], "external_model_requests": 0, "review_note": "未经人工抽验"}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
