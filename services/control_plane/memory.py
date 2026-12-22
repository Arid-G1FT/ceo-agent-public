import hashlib
import json
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from adapters.executors.kimi_code.provider import load_ledger
from packages.contracts.schemas import new_id, now
from services.control_plane.store import Store


router = APIRouter(prefix="/api/v1")
MEMORY_LAYERS = ("working", "attempt", "node", "project", "user", "global")
SECRET_PATTERN = re.compile(r"(?i)(bearer\s+\S+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+)")


class MemoryInput(BaseModel):
    scope_type: str = "project"
    scope_id: str | None = None
    type: str = "fact"
    normalized_key: str = ""
    statement: str = Field(min_length=1, max_length=10000)
    source_refs: list[dict] = Field(min_length=1)
    verification_status: str = "UNREVIEWED"
    sensitivity: str = "internal"
    cross_project: bool = False
    valid_until: str | None = None


def get_project(db, project_id):
    try:
        return db.get("projects", project_id)
    except KeyError:
        raise HTTPException(404, "project not found")


@router.get("/memory/layers")
def memory_layers():
    return [{"id": value, "default_cross_project": value == "global" and False} for value in MEMORY_LAYERS]


@router.post("/projects/{project_id}/memories", status_code=201)
def create_memory(project_id, body: MemoryInput):
    db = Store()
    get_project(db, project_id)
    if body.scope_type not in MEMORY_LAYERS or body.verification_status not in ("UNREVIEWED", "VERIFIED"):
        raise HTTPException(422, "invalid memory layer or verification status")
    if body.sensitivity == "secret" or SECRET_PATTERN.search(body.statement):
        db.event(project_id, "SECRET_MEMORY_REJECTED", {"reason": "sensitive_content", "content_retained": False}, new_id())
        raise HTTPException(422, "secret-like content is not accepted into memory")
    if body.scope_type == "global" and not body.cross_project:
        raise HTTPException(422, "global memory requires explicit cross_project scope")
    if body.verification_status == "VERIFIED" and not any(
        ref.get("type") in ("user_correction", "decision") for ref in body.source_refs
    ):
        raise HTTPException(422, "VERIFIED memory requires a decision or user correction source")
    status = body.verification_status
    conflict_id = None
    with db.transaction():
        if body.normalized_key:
            for old in db.list("memories", "project_id", project_id):
                if (old.get("normalized_key") == body.normalized_key
                        and old["verification_status"] in ("VERIFIED", "UNREVIEWED")
                        and old["statement"] != body.statement):
                    conflict = db.insert("memory_conflicts", {
                        "project_id": project_id, "normalized_key": body.normalized_key,
                        "existing_memory_id": old["memory_id"], "candidate_statement": body.statement,
                        "status": "OPEN", "resolution": "verified_user_decision_wins; no silent merge",
                    })
                    conflict_id = conflict["conflict_id"]
                    status = "CONTESTED" if old["verification_status"] == "VERIFIED" else status
                    break
        memory = db.insert("memories", {
            **body.model_dump(), "project_id": project_id, "scope_id": body.scope_id or project_id,
            "verification_status": status, "conflict_id": conflict_id,
            "review_note": "user/decision sourced" if status == "VERIFIED" else "未经人工抽验",
            "valid_from": now().isoformat(),
        })
        db.event(project_id, "MEMORY_CREATED", {
            "memory_id": memory["memory_id"], "verification_status": status, "conflict_id": conflict_id,
        }, new_id())
    return memory


@router.get("/projects/{project_id}/memories")
def query_memories(project_id, q: str = "", layer: str | None = None, include_expired: bool = False):
    db = Store()
    get_project(db, project_id)
    # Authorization and project scope are applied before keyword matching.
    scoped = db.list("memories", "project_id", project_id)
    scoped += [item for item in db.list("memories", "scope_type", "global")
               if item.get("cross_project") and item["verification_status"] == "VERIFIED"]
    terms = q.casefold()
    return [item for item in scoped
            if (include_expired or item["verification_status"] != "EXPIRED")
            and (not layer or item["scope_type"] == layer)
            and (not terms or terms in item["statement"].casefold())]


@router.get("/memories/{memory_id}")
def get_memory(memory_id):
    try:
        return Store().get("memories", memory_id)
    except KeyError:
        raise HTTPException(404, "memory not found")


@router.post("/memories/{memory_id}/correct")
def correct_memory(memory_id, body: dict):
    db = Store()
    try:
        old = db.get("memories", memory_id)
    except KeyError:
        raise HTTPException(404, "memory not found")
    statement = str(body.get("statement", "")).strip()
    if not statement or SECRET_PATTERN.search(statement):
        raise HTTPException(422, "a non-secret correction is required")
    with db.transaction():
        db.update("memories", memory_id, {"verification_status": "EXPIRED", "superseded_at": now().isoformat()},
                  int(body.get("expected_version", -1)))
        correction = db.insert("memories", {
            **{key: value for key, value in old.items() if key not in ("memory_id", "created_at", "updated_at", "superseded_at")},
            "statement": statement, "version": old["version"] + 1,
            "verification_status": "VERIFIED", "review_note": "user correction; source preserved",
            "source_refs": old["source_refs"] + [{"type": "user_correction", "id": new_id()}],
            "supersedes": memory_id, "conflict_id": None,
        })
        db.event(old["project_id"], "MEMORY_CORRECTED", {
            "old_memory_id": memory_id, "memory_id": correction["memory_id"], "version": correction["version"],
        }, new_id())
    return correction


def build_manifest(attempt_id):
    db = Store()
    try:
        attempt = db.get("attempts", attempt_id)
        task = db.get("tasks", attempt["task_id"])
        project = db.get("projects", task["project_id"])
        node = db.get("responsibility_nodes", task["node_id"])
        contract = db.list("responsibility_contracts", "node_id", node["node_id"])[-1]
    except (KeyError, IndexError):
        raise HTTPException(404, "attempt responsibility chain not found")
    memories = [item for item in db.list("memories", "project_id", project["project_id"])
                if item["verification_status"] == "VERIFIED"]
    artifacts = [db.get("artifacts", artifact_id) for artifact_id in attempt["artifact_ids"]]
    manifest = {
        "schema_version": "context-package/v1", "project_id": project["project_id"],
        "attempt_id": attempt_id, "task_id": task["task_id"], "node_id": node["node_id"],
        "status": "CURRENT", "project_updated_at": project["updated_at"],
        "goal_snapshot": project["goal"], "contract": contract,
        "responsibility": {"node_id": node["node_id"], "runtime_profile": node.get("runtime_profile")},
        "task_input": {"title": task["title"], "description": task["description"], "dependencies": task["dependencies"]},
        "memory_refs": [{"memory_id": item["memory_id"], "version": item["version"], "injection_reason": "verified_project_scope"} for item in memories],
        "artifact_refs": [{"artifact_id": item["artifact_id"], "version": item["version"], "sha256": item["sha256"]} for item in artifacts],
        "policy_version": "default-deny/v1", "playbook_version": attempt.get("playbook", {}).get("version", "LEGACY_UNPINNED"),
        "playbook": attempt.get("playbook", {"status": "LEGACY_UNPINNED", "playbook_id": None}),
        "model": attempt["model"], "grant_refs": [], "secret_refs_included": False,
        "preserved": ["contract", "non_goals", "permissions", "acceptance", "dependencies"],
    }
    manifest["input_hash"] = hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return db.insert("context_manifests", manifest)


@router.post("/attempts/{attempt_id}/context", status_code=201)
def create_context(attempt_id):
    return build_manifest(attempt_id)


@router.get("/context/{manifest_id}")
def get_context(manifest_id):
    db = Store()
    try:
        manifest = db.get("context_manifests", manifest_id)
        project = db.get("projects", manifest["project_id"])
    except KeyError:
        raise HTTPException(404, "context manifest not found")
    current_contract = db.list("responsibility_contracts", "node_id", manifest["node_id"])[-1]
    stale = project["updated_at"] != manifest["project_updated_at"] or current_contract["contract_id"] != manifest["contract"]["contract_id"]
    return {**manifest, "status": "STALE" if stale else "CURRENT"}


@router.post("/tasks/{task_id}/handoff", status_code=201)
def create_handoff(task_id):
    db = Store()
    try:
        task = db.get("tasks", task_id)
        node = db.get("responsibility_nodes", task["node_id"])
        contract = db.list("responsibility_contracts", "node_id", node["node_id"])[-1]
    except (KeyError, IndexError):
        raise HTTPException(404, "task responsibility chain not found")
    attempts = [db.get("attempts", attempt_id) for attempt_id in task["attempt_ids"]]
    latest_manifest = db.list("context_manifests", "attempt_id", attempts[-1]["attempt_id"])[-1] if attempts else None
    ledger = load_ledger()
    packet = {
        "contract": contract, "task": task,
        "decisions": db.list("decisions", "project_id", task["project_id"]),
        "attempts": attempts,
        "completed_artifact_refs": [artifact_id for attempt in attempts for artifact_id in attempt["artifact_ids"]],
        "failed_and_tried": [{"attempt_id": attempt["attempt_id"], "status": attempt["status"], "errors": attempt["validation_errors"]} for attempt in attempts if attempt["status"] in ("FAILED", "COMPLETED")],
        "open_questions": [item["statement"] for item in db.list("memories", "project_id", task["project_id"]) if item["type"] == "open_question" and item["verification_status"] != "EXPIRED"],
        "remaining_budget": {"scope": "provider-global", "tokens_used": ledger["total_tokens"], "requests_used": ledger["request_count"]},
        "permissions": contract["permissions"], "context_manifest": latest_manifest,
        "note": "自动交接包；未经人工抽验",
    }
    handoff = db.insert("handoffs", {
        "project_id": task["project_id"], "task_id": task_id, "node_id": node["node_id"], "packet": packet,
    })
    db.event(task["project_id"], "HANDOFF_CREATED", {"handoff_id": handoff["handoff_id"], "task_id": task_id}, new_id())
    return handoff


@router.get("/projects/{project_id}/handoffs")
def list_handoffs(project_id):
    return project_handoffs(Store(), project_id)


def project_handoffs(db, project_id):
    try:
        db.get("projects", project_id)
    except KeyError:
        raise HTTPException(404, "Project unavailable") from None
    return db.list("handoffs", "project_id", project_id)
