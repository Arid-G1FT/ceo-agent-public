from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, Field

from .enums import (
    AccessScope, AttemptStatus, DecisionStatus, DecisionType, GoalStatus,
    GrantStatus, NodeStatus, ProjectStatus, ResumeStatus, ReviewStatus,
    ReviewerType, SuspensionReason, TaskStatus,
)


def new_id():
    return str(uuid4())


def now():
    return datetime.now(timezone.utc)


class Project(BaseModel):
    project_id: str = Field(default_factory=new_id)
    title: str
    goal: str
    constraints: list[str] = []
    expected_deliverables: list[str] = []
    status: ProjectStatus = ProjectStatus.DRAFT
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
    created_by: str = "user"
    metadata: dict = {}


class Goal(BaseModel):
    goal_id: str = Field(default_factory=new_id)
    project_id: str
    description: str
    status: GoalStatus = GoalStatus.PENDING
    priority: int = 0
    created_at: datetime = Field(default_factory=now)


class ResponsibilityNode(BaseModel):
    node_id: str = Field(default_factory=new_id)
    project_id: str
    parent_node_id: str | None = None
    title: str
    description: str
    accountable_owner: str
    status: NodeStatus = NodeStatus.PENDING
    contract_version: str = "1.0"
    runtime_profile: str = "workflow_worker"
    created_at: datetime = Field(default_factory=now)


class ResponsibilityContract(BaseModel):
    contract_id: str = Field(default_factory=new_id)
    node_id: str
    version: str = "1.0"
    scope: str
    non_goals: list[str] = []
    acceptance_criteria: list[str] = []
    permissions: list[str] = []
    budget_limit: dict = {}
    created_at: datetime = Field(default_factory=now)


class Task(BaseModel):
    task_id: str = Field(default_factory=new_id)
    project_id: str
    node_id: str
    title: str
    description: str
    status: TaskStatus = TaskStatus.PENDING
    dependencies: list[str] = []
    attempt_ids: list[str] = []
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class Attempt(BaseModel):
    attempt_id: str = Field(default_factory=new_id)
    task_id: str
    execution_round_seq: int = 1
    status: AttemptStatus = AttemptStatus.PENDING
    provider: str
    model: str
    session_id: str | None = None
    receipt_id: str | None = None
    receipt_status: str = "VALID"
    receipt_repair_round: int = 0
    validation_errors: list[str] = []
    artifact_ids: list[str] = []
    evidence_ids: list[str] = []
    review_id: str | None = None
    suspension_id: str | None = None
    fencing_token: str = Field(default_factory=new_id)
    lease_expires_at: datetime | None = None
    cleanup_status: str = "PENDING"
    reconciliation_status: str = "PENDING"
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class Review(BaseModel):
    review_id: str = Field(default_factory=new_id)
    attempt_id: str
    reviewer_type: ReviewerType
    reviewer_id: str
    status: ReviewStatus
    findings: list[dict] = []
    evidence_refs: list[str] = []
    created_at: datetime = Field(default_factory=now)


class Event(BaseModel):
    event_id: str = Field(default_factory=new_id)
    project_id: str
    event_type: str
    payload: dict = {}
    causal_root_event_id: str | None = None
    causal_depth: int = 0
    coalescing_key: str | None = None
    input_event_ids: list[str] = []
    coalescing_reason: str | None = None
    created_at: datetime = Field(default_factory=now)


class Artifact(BaseModel):
    artifact_id: str = Field(default_factory=new_id)
    attempt_id: str
    name: str
    version: str = "1"
    sha256: str
    content_type: str = "text/plain"
    access_scope: AccessScope = AccessScope.PROJECT
    storage_path: str
    created_at: datetime = Field(default_factory=now)


class Evidence(BaseModel):
    evidence_id: str = Field(default_factory=new_id)
    task_id: str
    attempt_id: str
    artifact_id: str
    statement: str
    created_at: datetime = Field(default_factory=now)


class Decision(BaseModel):
    decision_id: str = Field(default_factory=new_id)
    project_id: str
    attempt_id: str | None = None
    decision_type: DecisionType
    status: DecisionStatus = DecisionStatus.PENDING
    requested_action: dict
    approved_action: dict | None = None
    grant_id: str | None = None
    outcome: dict | None = None
    reason: str = ""
    evidence_refs: list[str] = []
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=now)
    resolved_at: datetime | None = None


class Grant(BaseModel):
    grant_id: str = Field(default_factory=new_id)
    decision_id: str
    capability: str
    resource_path: str
    contract_version: str
    params_hash: str
    expires_at: datetime
    status: GrantStatus


class Suspension(BaseModel):
    suspension_id: str = Field(default_factory=new_id)
    attempt_id: str
    execution_round_seq: int
    reason_type: SuspensionReason
    waiting_ref: str
    provider_session_ref: str | None = None
    context_manifest_id: str
    artifact_refs: list[str] = []
    completed_action_refs: list[str] = []
    remaining_step_summary: str
    resume_status: ResumeStatus
    fencing_token: str
    created_at: datetime = Field(default_factory=now)
    expires_at: datetime
