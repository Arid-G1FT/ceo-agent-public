"""Read-only native handoff. Never call a model, carry identity, or follow redirects."""
import hashlib
import http.client
import json
import re
from uuid import UUID

STATUS = {"RECORDED", "MISSING", "UNVERIFIED", "INACTIVE", "CONFLICT", "UNKNOWN"}
STEPS = ("dispatch", "claim", "start", "submission", "independent_review")
ID = re.compile(r"(?:[a-f0-9]{64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\Z")


def _id(value):
    return value if isinstance(value, str) and ID.fullmatch(value) else None


def _step(item):
    if not isinstance(item, dict):
        return {"status": "UNKNOWN", "ref": None}
    return {"status": item.get("status") if item.get("status") in STATUS else "UNKNOWN",
            "ref": _id(item.get("ref"))}


def _read(port, path):
    # Fixed numeric loopback, no cookies, proxy, redirects, or browser-session headers.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", path, headers={"X-Workbench-View": "read"})
        response = connection.getresponse()
        if response.status != 200 or response.getheader("Content-Type", "").split(";")[0] != "application/json":
            raise ValueError("not the local workbench")
        data = response.read(2_097_153)
        if len(data) > 2_097_152:
            raise ValueError("snapshot too large")
        return json.loads(data)
    finally:
        connection.close()


def preview(payload, adapter, base, read=None):
    if set(payload) != {"project_id"}:
        raise ValueError("continuation-preview accepts only the selected project_id")
    pid = payload["project_id"]
    if not isinstance(pid, str) or str(UUID(pid)) != pid:
        raise ValueError("canonical project UUID required")
    source = {"codex-plugin": "codex", "dsh-plugin": "dsh"}.get(adapter)
    out = {"project_id": pid, "adapter": source or "UNKNOWN", "access": "READ_ONLY",
           "write_authority": "NONE", "provider_execution": "NOT_RUN"}
    if not source or base not in ("http://127.0.0.1:8000", "http://localhost:8000"):
        return {**out, "status": "UNKNOWN", "reason": "UNSUPPORTED_LOCAL_ADAPTER"}
    read = read or _read
    try:
        ready = "/api/v1/workbench/ready"
        a, b = read(8000, ready), read(7100, ready)
        keys = ("service", "backend", "build", "instance")
        if not (all(a.get(k) == b.get(k) for k in keys) and a["service"] == "ceo-agent-kernel" and
                a["backend"] == "sqlite" and re.fullmatch(r"[a-f0-9]{40}", a["build"]) and
                str(UUID(a["instance"])) == a["instance"]):
            raise ValueError("mismatched workbench")
        page = read(7100, "/api/v1/workbench/projects/" + pid)
        board = page["board"]
        trail = board["receipt_trail"]
        if type(trail.get("schema")) is not int or trail["schema"] != 1:
            raise ValueError("incompatible receipt schema")
        if trail.get("project_id") != pid or page.get("project_id") != pid:
            raise ValueError("wrong project")
        version = page["version"]
        if type(version) is not int or version < 1:
            raise ValueError("missing revision")
        orders = []
        for row in trail["orders"]:
            if not _id(row.get("task_id")):
                raise ValueError("invalid order")
            orders.append({"task_id": row["task_id"], "attempt_id": _id(row.get("attempt_id")),
                           "steps": {k: _step(row.get("steps", {}).get(k)) for k in STEPS}})
        if len({row["task_id"] for row in orders}) != len(orders):
            raise ValueError("ambiguous order")
        # Do not forward prose, file paths, broker details, signatures, lease or dispatch tickets.
        iteration = trail.get("iteration_id")
        if iteration is not None and not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", iteration):
            raise ValueError("invalid iteration")
        approval = _step(trail.get("approval"))
        receipt = page.get("receipt") or {}
        scope_ref = receipt.get("digest")
        snapshot = (hashlib.sha256(f"{a['instance']}:{a['build']}:{pid}:{version}:{scope_ref}".encode()).hexdigest()
                    if approval["status"] == "RECORDED" and approval["ref"] == scope_ref and _id(scope_ref)
                    and len(scope_ref) == 64 and page.get("implementation", {}).get("status") == "ACTIVE" else None)
        for row in orders:
            row["resume_ref"] = (hashlib.sha256(f"{snapshot}:{row['task_id']}:{row['attempt_id'] or ''}".encode()).hexdigest()
                                 if snapshot and row["steps"]["dispatch"]["status"] == "RECORDED" and
                                 all(step["status"] not in ("CONFLICT", "UNKNOWN") for step in row["steps"].values()) else None)
        return {**out, "status": "PREVIEW", "version": version,
                "iteration_id": iteration, "intent": {"status": _step(trail.get("intent"))["status"],
                "ref": iteration or _step(trail.get("intent"))["ref"]},
                "approval": {"status": approval["status"], "ref": None}, "owner_acceptance": _step(trail.get("owner_acceptance")),
                "orders": orders, "next": "CHECK_ON_EXISTING_PRIVATE_CHANNEL" if any(r["resume_ref"] for r in orders)
                else "NO_ELIGIBLE_RECEIPT"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return {**out, "status": "UNKNOWN", "reason": "WORKBENCH_OR_RECEIPTS_UNVERIFIED"}
