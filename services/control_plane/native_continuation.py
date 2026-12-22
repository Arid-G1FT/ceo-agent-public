"""Read-only continuity preflight; never transfer an agent's seat or authorization."""
import hashlib

from services.control_plane import native_dispatch, native_parallel, planning, workbench_owner, workbench_roles
from services.control_plane.host_common import get
from services.control_plane.planning import delivery, require


def check(db, team, state, expected, task_id):
    require(isinstance(expected, dict) and expected.keys() == {"project_id", "snapshot"} and
            task_id in state.get("bindings", {}) and expected["project_id"] == team.pid == state["project_id"],
            "selected project and current original order required", 409)
    work = state["engineering"]
    receipt = work.get("receipt") or {}
    require(state["stage"] == "ACTIVE" and receipt.get("method") == "WINDOWS_HELLO" and
            receipt.get("action") == "approve" and receipt.get("digest"), "no active implementation grant", 403)
    planning.live(db, state)
    snapshot = hashlib.sha256(f"{team.instance}:{team.build}:{team.pid}:{state['version']}:{receipt['digest']}"
                              .encode()).hexdigest()
    task = get(db, "tasks", task_id)
    attempt_id = task["attempt_ids"][-1] if task["attempt_ids"] else ""
    order_ref = hashlib.sha256(f"{snapshot}:{task_id}:{attempt_id}".encode()).hexdigest()
    require(expected["snapshot"] == order_ref, "stale preview; refresh the selected order", 409)
    require(workbench_owner.implementation(db, state, team.build, team.instance)["status"] == "ACTIVE"
            and receipt.get("proposal") == state.get("proposal") and receipt.get("iteration") == work.get("iteration")
            and not state["pending"] and not state["budget"]["reserved"]
            and native_parallel.held(state) == [],
            "scope inactive or an original request is unsettled", 409)
    require(task["project_id"] == team.pid and task_id not in state["holds"], "order unavailable", 409)
    # Original event, independent review, task stamp and current receiver. No new business approval.
    native_dispatch.verify_approval(db, state)
    binding = state["bindings"][task_id]
    delivery.authority(db, task, binding["handoff"]["receiver"])
    order = next((o for o in workbench_roles.board(db, team.pid, state["spec"]["lead"])["orders"]
                  if o["task_id"] == task_id), None)
    require(order and not order["hold"] and not order["waiting_for"]
            and order["phase"] in ("DISPATCHED", "CLAIMED", "RUNNING", "SUBMITTED", "RETURNED", "REWORK_REQUESTED"),
            "order not on an active continuation path", 409)
    return {"status": "CURRENT_BINDING_VERIFIED", "project_id": team.pid, "task_id": task_id,
            "version": state["version"], "write_performed": False, "next": "USE_EXISTING_NATIVE_CONTROLS",
            # Only the already-bound private coordinator sees the original task context.
            "context": {"goal": state["input"]["goal"], "approved_scope": receipt["scope"],
                        "order_title": task["title"]}}
