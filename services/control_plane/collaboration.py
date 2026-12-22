import hashlib
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from packages.contracts.schemas import Decision, new_id
from services.control_plane.store import Store


router = APIRouter(prefix="/api/v1")


class CollaborationInput(BaseModel):
    participant_node_ids: list[str] = Field(min_length=2)
    topic: str = Field(min_length=1, max_length=500)
    task_ids: list[str] = []
    max_rounds: int = Field(default=4, ge=1, le=4)


def get_collaboration(db, collaboration_id):
    try:
        thread = db.get("collaborations", collaboration_id)
        if thread.get("initiator_task_id"):
            raise HTTPException(403, "direct conversations require an active participant lease")
        return thread
    except KeyError:
        raise HTTPException(404, "collaboration not found")


@router.post("/projects/{project_id}/collaborations", status_code=201)
def create_collaboration(project_id, body: CollaborationInput):
    db = Store()
    nodes = []
    for node_id in body.participant_node_ids:
        try:
            node = db.get("responsibility_nodes", node_id)
        except KeyError:
            raise HTTPException(422, "participant node not found")
        if node["project_id"] != project_id:
            raise HTTPException(403, "cross-project collaboration is denied by default")
        nodes.append(node)
    collaboration = db.insert("collaborations", {
        **body.model_dump(), "project_id": project_id, "status": "OPEN",
        "common_owner_id": "project-root", "trace_id": new_id(),
        "max_messages_per_participant": 2, "message_count": 0,
    })
    db.event(project_id, "COLLABORATION_OPENED", {
        "collaboration_id": collaboration["collaboration_id"], "trace_id": collaboration["trace_id"],
    }, new_id())
    return collaboration


@router.get("/projects/{project_id}/collaborations")
def list_collaborations(project_id):
    return [c for c in Store().list("collaborations", "project_id", project_id) if not c.get("initiator_task_id")]


@router.get("/collaborations/{collaboration_id}")
def collaboration_detail(collaboration_id):
    db = Store()
    collaboration = get_collaboration(db, collaboration_id)
    collaboration["messages"] = db.list("collaboration_messages", "collaboration_id", collaboration_id)
    return collaboration


@router.post("/collaborations/{collaboration_id}/messages", status_code=201)
def add_message(collaboration_id, body: dict):
    db = Store()
    collaboration = get_collaboration(db, collaboration_id)
    sender = body.get("sender_node_id")
    if sender not in collaboration["participant_node_ids"] or not body.get("client_message_id"):
        raise HTTPException(422, "sender and client_message_id are required")
    dedupe = f"{collaboration_id}:{sender}:{body['client_message_id']}"
    existing = db.list("collaboration_messages", "dedupe_key", dedupe)
    if existing:
        return existing[0]
    if collaboration["status"] != "OPEN":
        raise HTTPException(409, "collaboration is not open")
    sender_count = len([item for item in db.list("collaboration_messages", "collaboration_id", collaboration_id)
                        if item["sender_node_id"] == sender])
    limit = min(collaboration["max_rounds"], collaboration["max_messages_per_participant"] * len(collaboration["participant_node_ids"]))
    if collaboration["message_count"] >= limit or sender_count >= collaboration["max_messages_per_participant"]:
        decision = db.insert("decisions", Decision(
            project_id=collaboration["project_id"], decision_type="APPROVAL",
            requested_action={"type": "COLLABORATION_LIMIT", "collaboration_id": collaboration_id},
            reason="collaboration reached its round or participant message limit",
        ))
        db.update("collaborations", collaboration_id, {"status": "ESCALATED", "decision_id": decision["decision_id"]})
        db.event(collaboration["project_id"], "COLLABORATION_ESCALATED", {
            "collaboration_id": collaboration_id, "decision_id": decision["decision_id"], "trace_id": collaboration["trace_id"],
        }, new_id())
        raise HTTPException(409, "collaboration limit reached; escalated to common owner")
    message = db.insert("collaboration_messages", {
        "collaboration_id": collaboration_id, "sender_node_id": sender,
        "client_message_id": body["client_message_id"], "dedupe_key": dedupe,
        "content": str(body.get("content", ""))[:10000], "side_effects": False,
        "trace_id": collaboration["trace_id"],
    })
    db.update("collaborations", collaboration_id, {"message_count": collaboration["message_count"] + 1})
    db.event(collaboration["project_id"], "COLLABORATION_MESSAGE", {
        "collaboration_id": collaboration_id, "message_id": message["message_id"], "trace_id": collaboration["trace_id"],
    }, new_id())
    return message


@router.post("/artifacts/{artifact_id}/versions", status_code=201)
def create_artifact_version(artifact_id, body: dict):
    db = Store()
    try:
        old = db.get("artifacts", artifact_id)
        attempt = db.get("attempts", body["attempt_id"])
    except KeyError:
        raise HTTPException(404, "artifact or attempt not found")
    task = db.get("tasks", attempt["task_id"])
    if old.get("host_identity") or attempt.get("host_identity"):
        raise HTTPException(403, "host revisions require a leased submission and a new review")
    root_id = old.get("logical_artifact_id", old["artifact_id"])
    versions = [item for item in db.list("artifacts") if item.get("logical_artifact_id", item["artifact_id"]) == root_id]
    content = str(body.get("content", "")).encode("utf-8")
    if not content:
        raise HTTPException(422, "version content is required")
    new_artifact_id = new_id()
    root = Path(os.environ.get("CEO_AGENT_ARTIFACTS", "data/artifacts"))
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{new_artifact_id}.txt"
    path.write_bytes(content)
    artifact = db.insert("artifacts", {
        "artifact_id": new_artifact_id, "logical_artifact_id": root_id,
        "attempt_id": attempt["attempt_id"], "project_id": task["project_id"],
        "name": old["name"], "version": str(max(int(item["version"]) for item in versions) + 1),
        "sha256": hashlib.sha256(content).hexdigest(), "content_type": old["content_type"],
        "access_scope": old["access_scope"], "storage_path": str(path.resolve()),
        "data_classification": body.get("data_classification", old.get("data_classification", "internal")),
        "review_status": "UNVERIFIED", "supersedes": old["artifact_id"], "review_note": "未经人工抽验",
    })
    db.event(task["project_id"], "ARTIFACT_VERSION_CREATED", {
        "artifact_id": new_artifact_id, "supersedes": old["artifact_id"], "version": artifact["version"],
    }, new_id())
    return artifact


@router.post("/collaborations/{collaboration_id}/artifact-requests")
def request_artifact(collaboration_id, body: dict, response: Response):
    db = Store()
    collaboration = get_collaboration(db, collaboration_id)
    if body.get("requester_node_id") not in collaboration["participant_node_ids"]:
        raise HTTPException(403, "requester is not a collaboration participant")
    try:
        artifact = db.get("artifacts", body["artifact_id"])
        attempt = db.get("attempts", artifact["attempt_id"])
    except KeyError:
        raise HTTPException(404, "artifact version not found")
    task = db.get("tasks", attempt["task_id"])
    if task["project_id"] != collaboration["project_id"]:
        raise HTTPException(403, "cross-project artifact access is denied")
    if artifact.get("data_classification") in ("confidential", "secret"):
        decision = db.insert("decisions", Decision(
            project_id=collaboration["project_id"], decision_type="APPROVAL",
            requested_action={
                "type": "SENSITIVE_ARTIFACT_REQUEST", "artifact_id": artifact["artifact_id"],
                "requester_node_id": body["requester_node_id"], "capability": "artifact.read",
                "resource_path": f"project/{collaboration['project_id']}/artifacts/{artifact['artifact_id']}",
                "params": {"artifact_version": artifact["version"]},
            },
        ))
        response.status_code = 202
        return {"status": "REQUIRE_APPROVAL", "decision_id": decision["decision_id"], "content_disclosed": False}
    reviewed = artifact.get("review_status") not in ("UNVERIFIED", "REJECTED") and attempt["review_id"] and attempt["evidence_ids"]
    if not reviewed:
        raise HTTPException(409, "only an evidenced and independently reviewed artifact can be reused")
    db.event(collaboration["project_id"], "ARTIFACT_REUSED", {
        "collaboration_id": collaboration_id, "artifact_id": artifact["artifact_id"],
        "version": artifact["version"], "trace_id": collaboration["trace_id"],
    }, new_id())
    return {
        "status": "AUTHORIZED", "artifact_id": artifact["artifact_id"], "artifact_version": artifact["version"],
        "sha256": artifact["sha256"], "download_url": f"/api/v1/artifacts/{artifact['artifact_id']}/download",
        "pinned": True, "new_provider_execution": False,
    }


@router.post("/collaborations/{collaboration_id}/resolve")
def resolve_collaboration(collaboration_id, body: dict):
    db = Store()
    collaboration = get_collaboration(db, collaboration_id)
    conclusion_id = body.get("conclusion_artifact_id")
    status = "UNVERIFIED"
    if conclusion_id:
        artifact = db.get("artifacts", conclusion_id)
        attempt = db.get("attempts", artifact["attempt_id"])
        if attempt["review_id"] and attempt["evidence_ids"] and artifact.get("review_status") != "UNVERIFIED":
            status = "REVIEWED"
    collaboration = db.update("collaborations", collaboration_id, {
        "status": "RESOLVED", "conclusion_artifact_id": conclusion_id, "conclusion_status": status,
    })
    db.event(collaboration["project_id"], "COLLABORATION_RESOLVED", {
        "collaboration_id": collaboration_id, "conclusion_status": status, "trace_id": collaboration["trace_id"],
    }, new_id())
    return collaboration
