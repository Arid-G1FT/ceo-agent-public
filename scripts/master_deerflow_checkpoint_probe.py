"""Exercise one side-effect-free interrupt on a persistent, isolated official Gateway."""
import hashlib
import json
from pathlib import Path
import secrets
import sys
import tempfile
from uuid import UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from scripts.master_deerflow_artifact_probe import MODEL, PROMPT, claim
from scripts.master_deerflow_context_probe import COMPACT, TOOLS, prepare_scoped_gateway
from scripts.master_deerflow_probe import gateway
from scripts.master_deerflow_recovery_probe import wait_until
from scripts.master_deerflow_run import kernel_api, post
from services.control_plane.host import fingerprint
from services.control_plane.store import Store


def wait_status(poll, target):
    def finished():
        current = poll()["status"]
        if current != target and current not in ("running", "pending"):
            raise RuntimeError(f"expected {target} but observed {current}")
        return current == target
    wait_until(finished, f"deadline waiting for {target}")


def expect_conflict(request):
    try:
        request()
    except RuntimeError as exc:
        if str(exc) == "DeerFlow HTTP 409":
            return 409
        raise
    raise AssertionError("Expected official Gateway conflict")


def run(*, kernel_continuation=False):
    directory = Path(tempfile.mkdtemp(prefix="deerflow-files-checkpoint-", dir=ROOT / ".tools"))
    env = prepare_scoped_gateway(directory)
    marker = "SCOPE_" + secrets.token_hex(8)
    with kernel_api(directory) as kernel:
        order, _ = claim(kernel, directory, prompt=f"{PROMPT} WAIT_AT_CHECKPOINT {marker}. "
                            "The synthetic read-only prompt accepts continue.", fixture_tools=TOOLS)
        att = order["attempt_id"]
        base = f"/api/threads/{att}"
        with gateway(directory, 1, env) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            parent = worker.start(order)["run_id"]
            wait_status(lambda: worker.poll(order, parent), "waiting_for_input")
            state = threads._request("GET", base + "/state")
            assert marker in json.dumps(state["tasks"])
            ident = state["checkpoint_id"]
            blocked = expect_conflict(lambda: threads._request("POST", base + "/compact", COMPACT))
        with gateway(directory, 2, env) as port:
            threads = DeerFlowThreads(port)
            worker = DeerFlowWorker(kernel, threads, MODEL)
            dispatch = {"identity": order["identity"], "capability_id": fingerprint(order["identity"]),
                        "idempotency_key": "weekly-sales-files"}
            recovered, current = worker.recover(order["task_id"], dispatch)
            assert current["status"] == "waiting_for_input" and current["run_id"] == parent
            state = threads._request("GET", base + "/state")
            assert ident == state["checkpoint_id"] and marker in json.dumps(state["tasks"])
            if kernel_continuation:
                checkpoint, interrupt = threads.pending_input(att)
                assert checkpoint == ident
                data = {"parent_run_id": parent, "checkpoint_id": ident, "interrupt_id": interrupt,
                        "reply_sha256": hashlib.sha256(b"continue").hexdigest(), "model_name": MODEL}
                action = {"capability": "deerflow", "resource_path": "deerflow/" + order["task_id"],
                          "actions": ["resume"], "params": data}
                decision = post(kernel, "/api/v1/decisions", {"project_id": order["project_id"], "requested_action": action})
                post(kernel, f"/api/v1/decisions/{decision['decision_id']}/approve", {"approved_action": action})
                grant = post(kernel, "/api/v1/permissions/grants", {"node_id": order["node_id"],
                             "decision_id": decision["decision_id"]})
                def proceed():
                    return worker.resume_checkpoint(recovered, parent, ident, interrupt, "continue")
                child = proceed()["run_id"]
                assert child != parent and proceed()["run_id"] == child
                wait_status(lambda: worker.poll(recovered, child), "success")
                receipt = worker.submit_receipt(recovered, child)
                assert receipt["status"] == "SUBMITTED" and receipt == worker.submit_receipt(recovered, child)
                db = Store()
                assert len(db.list("host_results")) == 1 and len(db.list("attempts")) == 1
                attempt = db.get("attempts", att)
                relation, = attempt["deerflow_continuations"]
                assert attempt["deerflow_run_id"] == parent and attempt["deerflow_current_run_id"] == child
                assert relation["grant_id"] == grant["grant_id"] and relation["checkpoint_id"] == ident
                events = [r["payload"] for r in db.events(order["project_id"], limit=1000)["items"]
                          if r["event_type"] == "DEERFLOW_RUN_EVENT"]
                assert {e["run_id"] for e in events} == {parent, child}
                assert len({(e["run_id"], e["seq"]) for e in events}) == len(events)
                return {"directory": str(directory), "attempt_id": att, "root_run_id": parent, "current_run_id": child,
                        "receipt": receipt["status"], "result_rows": 1, "paused_checkpoint": ident, "resume_grant": grant["grant_id"],
                        "original_grant": attempt["deerflow_grant_id"], "paused_across_gateway_restart": True,
                        "compaction_while_waiting_http": blocked, "same_key_same_child": True, "journal_events": len(events),
                        "root_event_cursor": relation["parent_event_cursor"], "resumed_event_cursor": attempt["deerflow_event_cursor"],
                        "files": [db.get("artifacts", i)["name"] for i in receipt["artifact_ids"]],
                        "external_model_requests": 0, "review_note": "未经人工抽验"}
            body = {"command": {"resume": "continue"}, "config": {"configurable": {"model_name": MODEL}},
                    "metadata": {"ceo_agent_attempt_id": att}}
            key = {"Idempotency-Key": str(uuid5(UUID(parent), "synthetic_read_only_continue:" + ident))}
            def submit(request):
                return threads._request("POST", base + "/runs", request, headers=key)
            child = submit(body)["run_id"]
            assert child != parent and submit(body)["run_id"] == child
            conflicting = expect_conflict(lambda: submit({**body, "command": {"resume": "different"}}))
            wait_status(lambda: threads.get_run(att, child), "success")
            assert submit(body)["run_id"] == child
            state = threads._request("GET", base + "/state")
            assert not state["tasks"] and state["checkpoint_id"] != ident
            parent_status = threads.get_run(att, parent)["status"]
            owner = worker._run_owner(recovered, child)
            refusal = kernel.post(f"/api/v2/host/attempts/{att}/deerflow-run", json=owner).status_code
            assert refusal == 409 and Store().get("attempts", att)["deerflow_run_id"] == parent
            assert not Store().list("host_results")
            return {"directory": str(directory), "attempt_id": att, "parent_run_id": parent, "paused_checkpoint": ident,
                    "paused_across_gateway_restart": True, "compaction_while_waiting_http": blocked,
                    "resumed_run_id": child, "resumed_status": "success", "parent_status_after_resume": parent_status,
                    "final_checkpoint": state["checkpoint_id"], "same_key_same_child": True,
                    "conflicting_resume_http": conflicting, "kernel_direct_child_rebind_http": refusal,
                    "kernel_results": 0, "external_model_requests": 0, "review_note": "未经人工抽验"}


if __name__ == "__main__":
    print(json.dumps(run(kernel_continuation="--kernel" in sys.argv[1:]), ensure_ascii=False))
