"""Frozen host execution charters. Owner commands run inside the trusted Kernel."""
from datetime import datetime
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field, field_validator, model_validator

from packages.contracts.schemas import Decision, new_id, now
from packages.contracts.v2 import Contract, HostIdentity, Text
from services.control_plane import host_common as host
from services.control_plane.domain import params_hash
from services.control_plane.store import Store

router = APIRouter(prefix="/api/v2/host")
PROTECTED = {".git", ".env", ".ssh", ".codex", ".agents", "agents.md", ".venv", "node_modules"}
NATIVE = ("native_files", "native_tools", "native_network", "native_cleanup")


def safe_parts(value):
    parts = value.split("/")
    for name in parts:
        if (not name or name.endswith((".", " ")) or name.casefold() in PROTECTED
                or name.casefold().startswith(".env.") or re.search(r'[\\:*?"<>|\x00-\x1f]', name)
                or PureWindowsPath(name).is_reserved()):
            raise ValueError("invalid workspace path")
    return parts


class Charter(Contract):
    read: list[Text] = Field(default_factory=list, max_length=100)
    write: list[Text] = Field(default_factory=list, max_length=100)
    tools: list[Text] | None = None
    network: Literal["deny", "host_policy"] = "deny"
    require: list[Literal["native_files", "native_tools", "native_network", "native_cleanup"]] = []
    harness: Text | None = None
    require_native_receipt: bool = Field(default=False, strict=True)
    native_json_file: str | None = Field(default=None, max_length=128, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def output_contract(self):
        name = self.native_json_file
        if name is not None and (not self.require_native_receipt or self.network != "host_policy"
                or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.json", name) or len(safe_parts(name)) != 1):
            raise ValueError("JSON delivery needs a supervised native order and a plain .json filename")
        return self

    @field_validator("read", "write")
    @classmethod
    def paths(cls, roots):
        for root in roots:
            safe_parts(root)
        return roots


class Lease(Contract):
    identity: HostIdentity
    lease_id: Text
    fencing_token: Text


def active(db, attempt_id, body):
    from services.control_plane.host import active_result
    attempt = active_result(db, body, attempt_id)
    task = host.get(db, "tasks", attempt["task_id"])
    if (attempt["status"] != "RUNNING" or not attempt.get("lease_expires_at")
            or datetime.fromisoformat(attempt["lease_expires_at"]) <= now()
            or task["status"] != "IN_PROGRESS" or task["attempt_ids"][-1] != attempt_id
            or host.get(db, "projects", task["project_id"])["status"] != "ACTIVE"
            or host.get(db, "responsibility_nodes", task["node_id"])["status"] != "ACTIVE"
            or any(not item["enabled"] for item in db.list("settings", "setting_id", "execution"))):
        raise HTTPException(409, "work order is no longer active")
    record = host.get(db, "host_work_orders", attempt_id)
    check_proof(db, record["order"])
    return record


def amend(db, task_id, expected_version, spec):
    """Ordinary edits affect future claims. Revoke authority through the existing node gate."""
    with db.transaction():
        host.locked(db)
        task = host.get(db, "tasks", task_id)
        if task.get("planning"):
            raise HTTPException(409, "bound charter changes need a planning revision")
        if task.get("charter_version", 1) != expected_version:
            raise HTTPException(409, "charter version conflict")
        host.reject_secret(spec.model_dump())
        validate_tools(spec, db.list("responsibility_contracts", "node_id", task["node_id"])[-1])
        change = {"charter_spec": spec.model_dump(), "charter_version": expected_version + 1}
        db.update("tasks", task_id, change)
        host.emit(db, task["project_id"], "CHARTER_UPDATED", {"task_id": task_id, **change})
        return change


def validate_tools(spec, contract):
    if spec.tools is not None and not set(spec.tools) <= set(contract["permissions"]):
        raise HTTPException(403, "charter exceeds responsibility permissions")


def attest(db, capability_id, verified, expires, build):
    """Trusted operator only. Bind exact tested declaration and per-control evidence hashes."""
    if (not verified or not set(verified) <= set(NATIVE) or not build.strip()
            or expires.tzinfo is None or expires <= now()
            or any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in verified.values())):
        raise HTTPException(422, "current build and test evidence required")
    with db.transaction():
        host.locked(db)
        cap = host.get(db, "host_capabilities", capability_id)["declaration"]
        key = "verified-host:" + host.fingerprint(cap)
        proof = {"proof_id": new_id(), "enabled": True, "verified": verified,
                 "expires_at": expires.isoformat(), "build": build}
        if db.list("settings", "setting_id", key):
            return db.update("settings", key, proof)
        return db.insert("settings", {"setting_id": key, **proof})


def withdraw(db, capability_id):
    with db.transaction():
        host.locked(db)
        cap = host.get(db, "host_capabilities", capability_id)["declaration"]
        return db.update("settings", "verified-host:" + host.fingerprint(cap), {"enabled": False})


def proof_for(db, cap):
    records = db.list("settings", "setting_id", "verified-host:" + host.fingerprint(cap))
    if not records or not records[0].get("enabled") or datetime.fromisoformat(records[0]["expires_at"]) <= now():
        return {}
    return records[0]


def check_proof(db, order):
    rules = (order.get("charter") or {}).get("rules", {})
    if rules and host.fingerprint(rules) != order["charter"]["sha256"]:
        raise HTTPException(409, "charter changed after claim")
    if order.get("task_input", {}).get("routing_policy"):
        from services.control_plane.routing import grant
        grant(db, order["project_id"], order["task_input"]["routing_policy"]["grant_id"])
    if order.get("task_input", {}).get("native_booking"):
        from services.control_plane import meter
        runs = host.get(db, "host_work_orders", order["attempt_id"]).get("native_runs", [])
        if runs and runs[-1].get("window_id"):
            meter.window(db, order["project_id"], runs[-1]["meter"], [])
    if rules.get("require"):
        cap = host.registered(db, order["identity"])["declaration"]
        proof = proof_for(db, cap)
        if not proof or proof["proof_id"] != rules.get("proof_id"):
            raise HTTPException(403, "host evidence expired, superseded or revoked")


def contains(root, path):
    return path == root or path.startswith(root + "/")


def check_writers(db, task, roots):
    if not roots:
        return
    for record in db.list("host_work_orders"):
        order = record["order"]
        if order["project_id"] != task["project_id"]:
            continue
        owned = (order.get("charter") or {}).get("rules", {}).get("write", [])
        if not owned:
            continue
        previous = db.get("attempts", record["attempt_id"])
        if previous["status"] not in ("RUNNING", "SUSPENDED") and not record.get("native_active"):
            continue
        for new in roots:
            for old in owned:
                a, b = new.casefold(), old.casefold()
                if contains(a, b) or contains(b, a):
                    raise HTTPException(409, "workspace already has a writer")


def freeze(db, task, contract, cap, order):
    spec = Charter.model_validate(task.get("charter_spec") or {})
    validate_tools(spec, contract)
    if spec.harness and order["identity"]["harness"] != spec.harness:
        raise HTTPException(403, "task assigned to another harness")
    if spec.require_native_receipt and (cap["workspace"] != "native-text-job"
            or order["identity"]["harness"] not in ("antigravity", "claude-code", "codex")
            or spec.network != "host_policy" or "text" not in cap["tools"]):
        raise HTTPException(403, "task requires a supervised native provider receipt")
    proof = proof_for(db, cap)
    matrix = {"lease": "KERNEL", "review": "KERNEL", "release": "KERNEL", "workspace": "KERNEL",
              "outbound": "KERNEL", "budget": "KERNEL" if task.get("routing_policy") else "DECLARED"}
    for name in NATIVE:
        matrix[name] = "HOST" if name in proof.get("verified", []) else "UNSUPPORTED"
    if any(matrix[key] != "HOST" for key in spec.require):
        raise HTTPException(403, "required native protection has no verified implementation")
    check_writers(db, task, spec.write)
    tools = spec.tools if spec.tools is not None else contract["permissions"]
    rules = {**spec.model_dump(), "version": task.get("charter_version", 1), "task_id": task["task_id"],
             "contract_id": contract["contract_id"], "writer": order["identity"],
             "tools": sorted(set(tools) & set(cap["tools"])), "tool_allowlist": spec.tools,
             "budget": contract["budget_limit"],
             "stop_conditions": order["stop_conditions"], "enforcement": matrix,
             "proof_id": proof.get("proof_id"), "evidence": proof.get("verified", {}),
             "verified_build": proof.get("build"),
             "origin": "responsibility_contract+task_policy"}
    return {"rules": rules, "sha256": host.fingerprint(rules)}


class FileAction(Lease):
    operation: Text
    path: str = Field(min_length=1, max_length=500)
    content: str | None = Field(default=None, max_length=200000)


def allowed_path(rules, operation, path):
    if ("files" not in rules["tools"] or operation not in ("read", "write")
            or not any(contains(root, path) for root in rules[operation])):
        raise HTTPException(403, "workspace action outside charter")
    try:
        return safe_parts(path)
    except ValueError as error:
        raise HTTPException(403, str(error)) from None


def workspace_destination(order, operation, path):
    parts = allowed_path(order["charter"]["rules"], operation, path)
    root = Path(os.environ.get("CEO_AGENT_WORKSPACES", "data/workspaces")).resolve()
    dest = root
    for part in [order["project_id"], *parts]:
        dest = dest / part
        if dest.is_symlink() or getattr(dest, "is_junction", lambda: False)():
            raise HTTPException(403, "links are not workspace resources")
        if dest.exists():
            meta = dest.stat()
            if getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise HTTPException(403, "linked paths denied")
            if not dest.is_dir() and (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1):
                raise HTTPException(403, "regular, unshared files required")
    if not dest.resolve().is_relative_to(root / order["project_id"]) or dest.is_dir():
        raise HTTPException(403, "invalid resource")
    return dest


def iteration_stamp(state, order, operation, path, dest):
    """Only a sealed source or an acknowledged current-round write can be consumed or replaced."""
    work = state["engineering"]
    correction = work.get("execution_link", {}).get("correction")
    if operation == "write" and correction and (order["task_id"] != correction["task"] or path != correction["path"]):
        raise HTTPException(403, "only the confirmed correction file may change")
    if operation == "write" and path not in order["charter"]["rules"]["write"]:
        raise HTTPException(403, "delegated writes require an exact filename")
    source = work["iteration"]["sources"].get(path)
    if source:
        if operation == "write":
            raise HTTPException(403, "read-only prior delivery")
        return source
    last = next((entry for entry in reversed(work["execution"]) if entry["status"] == "APPLIED"
                 and entry.get("action") == "files" and path in entry["result"]["written"]), None)
    if operation == "read":
        if not last:
            raise HTTPException(403, "unregistered round file")
        return last["result"]["written"][path]
    if not last:
        if dest.exists():
            raise HTTPException(403, "another writer already owns this file")
        return None
    if (last["task"] != order["task_id"] or not dest.is_file() or dest.stat().st_size > 800000
            or hashlib.sha256(dest.read_bytes()).hexdigest() != last["result"]["written"][path]):
        raise HTTPException(403, "changed or unowned round file")
    return last["result"]["written"][path]


def workspace_file(order, body, *, state=None):
    dest = workspace_destination(order, body.operation, body.path)
    delegated = (order.get("task_input", {}).get("planning") or {}).get("delegation")
    if delegated:
        if not state or state["project_id"] != order["project_id"]:
            raise HTTPException(403, "missing iteration binding")
        expected = iteration_stamp(state, order, body.operation, body.path, dest)
    if body.operation == "write":
        if body.content is None:
            raise HTTPException(422, "content required")
        host.reject_secret(body.content)
        data = body.content.encode()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        try:
            if delegated and expected is None:
                # Publish the first write atomically without replacing a racing writer.
                os.link(temp, dest)
            else:
                os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
    else:
        if not dest.is_file() or dest.stat().st_size > 800000:
            raise HTTPException(404, "workspace file unavailable")
        data = dest.read_bytes()
    result = {"path": body.path, "operation": body.operation, "sha256": hashlib.sha256(data).hexdigest()}
    if body.operation == "read":
        if delegated and expected != result["sha256"]:
            raise HTTPException(403, "workspace file changed since the receipt")
        result["content"] = data.decode()
    return result


@router.post("/attempts/{attempt_id}/workspace")
def workspace(attempt_id: str, body: FileAction):
    db = Store()
    with db.transaction():
        host.locked(db)
        order = active(db, attempt_id, body)["order"]
        if not order.get("charter"):
            raise HTTPException(403, "legacy order has no managed workspace")
        if (order.get("task_input", {}).get("planning") or {}).get("delegation"):
            result = workspace_file(order, body, state=host.get(db, "planning_cases", order["project_id"]))
        else:
            result = workspace_file(order, body)
        host.emit(db, order["project_id"], "WORKSPACE_ACCESS", {
            "attempt_id": attempt_id, "operation": body.operation, "sha256": result["sha256"]})
        return result


def artifact_stamp(item):
    return host.fingerprint({k: item.get(k) for k in (
        "artifact_id", "attempt_id", "name", "sha256", "version", "logical_artifact_id", "supersedes")})


class OriginalProofError(HTTPException):
    """An expected read failure, safe to project without copying a path or exception message."""
    def __init__(self, http_status, detail, proof_status, reason, *, exhausts_budget=False):
        super().__init__(http_status, detail)
        self.proof_status, self.reason, self.exhausts_budget = proof_status, reason, exhausts_budget


def host_artifact_bytes(item, attempt, task, *, max_bytes=None):
    root = Path(os.environ.get("CEO_AGENT_ARTIFACTS", "data/artifacts")).resolve()
    path = Path(item["storage_path"])
    aid = item["artifact_id"]
    # Never probe a missing file until the project, owner and expected location match.
    if (item["attempt_id"] != attempt["attempt_id"] or aid not in attempt["artifact_ids"]
            or item.get("project_id") != task["project_id"] or item.get("host_identity") != attempt["host_identity"]
            or path.parent != root or path.name not in (aid, aid + ".txt")):
        raise OriginalProofError(409, "file or owner differs from host submission", "CONFLICT", "ORIGINAL_BINDING_MISMATCH")
    if max_bytes is None:
        # Retain the existing non-workbench callers' failed-read behavior.
        if not path.is_file() or path.is_symlink() or path.resolve() != path or path.stat().st_nlink != 1:
            raise HTTPException(409, "file or owner differs from host submission")
        data = path.read_bytes()
    else:
        reading = False
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or path.is_symlink() or path.resolve() != path
                    or info.st_nlink != 1):
                raise OriginalProofError(409, "file or owner differs from host submission", "CONFLICT", "ORIGINAL_BINDING_MISMATCH")
            if info.st_size > max_bytes:
                raise OriginalProofError(413, "artifact exceeds verification budget", "UNVERIFIED", "VERIFICATION_BUDGET", exhausts_budget=True)
            with path.open("rb") as stream:
                reading = True
                data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise OriginalProofError(413, "artifact exceeds verification budget", "UNVERIFIED", "VERIFICATION_BUDGET", exhausts_budget=True)
        except FileNotFoundError:
            raise OriginalProofError(404, "accepted original is missing", "UNVERIFIED", "ORIGINAL_MISSING", exhausts_budget=reading) from None
        except OSError:
            raise OriginalProofError(503, "original is not readable", "UNVERIFIED", "ORIGINAL_UNAVAILABLE", exhausts_budget=reading) from None
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise OriginalProofError(409, "artifact digest mismatch", "CONFLICT", "ORIGINAL_DIGEST_MISMATCH", exhausts_budget=True)
    return data


def reviewed(db, artifact_id, project_id=None, *, max_bytes=None):
    item = host.get(db, "artifacts", artifact_id)
    attempt = host.get(db, "attempts", item["attempt_id"])
    task = host.get(db, "tasks", attempt["task_id"])
    if (project_id is not None and task["project_id"] != project_id
            or item.get("project_id", task["project_id"]) != task["project_id"]
            or item.get("data_classification") in ("confidential", "secret")
            or item.get("access_scope", "PROJECT") not in ("PROJECT", "project")
            or item["artifact_id"] not in attempt["artifact_ids"] or not attempt.get("review_id")):
        raise HTTPException(403, "artifact is not available to this project")
    review = host.get(db, "reviews", attempt["review_id"])
    receipt = host.get(db, "host_reviews", attempt["review_id"])
    if (review["attempt_id"] != attempt["attempt_id"] or review.get("reviewer_type") != "HOST_INDEPENDENT"
            or review.get("conclusion") != "PASSED" or review.get("unverified")
            or receipt["response"] != review or set(review["evidence_refs"]) != set(attempt["evidence_ids"])
            or "artifact_stamps" in receipt and receipt["artifact_stamps"].get(artifact_id) != artifact_stamp(item)):
        raise HTTPException(409, "independent acceptance required")
    evidence = [host.get(db, "evidence", eid) for eid in review["evidence_refs"]]
    if ("evidence_stamps" in receipt and receipt["evidence_stamps"] !=
            {e["evidence_id"]: host.fingerprint(e) for e in evidence}
            or any(e["task_id"] != task["task_id"] or e["attempt_id"] != attempt["attempt_id"] for e in evidence)
            or {e["artifact_id"] for e in evidence} != set(attempt["artifact_ids"])):
        raise HTTPException(409, "accepted evidence no longer covers the submission")
    return task, item, host_artifact_bytes(item, attempt, task, max_bytes=max_bytes)


def release_action(item):
    return {"capability": "release", "actions": ["publish"], "environment": "isolated",
            "resource_path": f"project/{item['project_id']}/artifacts/{item['artifact_id']}",
            "params": {key: item[key] for key in ("artifact_id", "version", "sha256")}}


def _release_not_reworked(db, task, item):
    # Historical acceptance remains readable; a QA-reopened version is not release authority.
    if any((s.get("rework") or s.get("recheck") or {}).get("attempt_id")==item["attempt_id"]
           for s in db.list("settings","native_dispatch_project",task["project_id"])):
        raise HTTPException(409, "artifact version superseded by QA rework or a new inspection")


def release_request(db, artifact_id):
    with db.transaction():
        host.locked(db)
        task, item, _ = reviewed(db, artifact_id)
        _release_not_reworked(db, task, item)
        decision = db.insert("decisions", Decision(project_id=task["project_id"], decision_type="APPROVAL",
                             requested_action=release_action(item), reason="Publish verified version to isolated target"))
        host.emit(db, task["project_id"], "DECISION_REQUESTED", {"decision_id": decision["decision_id"]})
        return decision


def release(db, artifact_id, grant_id):
    """The isolated receiver is a durable, local, idempotent mailbox. No network I/O."""
    with db.transaction():
        host.locked(db)
        task, item, data = reviewed(db, artifact_id)
        _release_not_reworked(db, task, item)
        grant = host.get(db, "policy_grants", grant_id)
        decision = host.get(db, "decisions", grant["decision_id"])
        action = release_action(item)
        if (grant["status"] != "ACTIVE" or grant["node_id"] != task["node_id"]
                or host.get(db, "responsibility_nodes", task["node_id"])["status"] != "ACTIVE"
                or datetime.fromisoformat(grant["expires_at"]) <= now()
                or grant["capability"] != "release" or grant["environment"] != "isolated"
                or grant["actions"] != ["publish"] or grant["resource_root"] != action["resource_path"]
                or grant["params_hash"] != params_hash(action["params"])
                or decision["status"] != "APPROVED" or decision.get("approved_action") != action):
            raise HTTPException(403, "owner approval for this exact version and target required")
        key = "isolated-release:" + artifact_id
        previous = db.list("settings", "setting_id", key)
        if previous:
            return previous[0]["receipt"]
        receipt = {**action["params"], "grant_id": grant_id, "target": "isolated", "delivery_id": new_id()}
        db.insert("settings", {"setting_id": key, "kind": "isolated_release",
                               "receipt": receipt, "content": data.decode()})
        host.emit(db, task["project_id"], "ISOLATED_RELEASE", receipt)
        return receipt
