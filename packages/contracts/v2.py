"""Frozen ceo-v2/1 contract. Harnesses submit proposals; Kernel owns state."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from packages.contracts.schemas import now

Text = Annotated[str, Field(min_length=1)]
Route = Literal["direct_answer", "memory_query", "tool_call", "schedule", "project", "decision"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HostIdentity(Contract):
    harness: Text
    provider_session_id: Text
    agent_id: Text


class Usage(Contract):
    status: Literal["OBSERVED", "UNAVAILABLE"] = "UNAVAILABLE"
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    source_ref: str | None = None

    @model_validator(mode="after")
    def observed_only(self):
        if self.status == "UNAVAILABLE" and (self.input_tokens is not None or self.output_tokens is not None):
            raise ValueError("unavailable usage must not contain estimates")
        if self.status == "OBSERVED" and (not self.source_ref or self.input_tokens is None or self.output_tokens is None):
            raise ValueError("observed usage requires source and both counts")
        return self


VersionText = Annotated[str, Field(strict=True, max_length=48, pattern=r"^[0-9]+(?:\.[0-9]+){1,3}(?:[-+._][A-Za-z0-9]+)*$")]


class DeerFlowToolVersions(Contract):
    python: VersionText
    deerflow_harness: VersionText
    deerflow_extension_api: VersionText
    uvicorn: VersionText


class DeerFlowExecutionManifest(Contract):
    schema_version: Literal["deerflow-execution-manifest/v1"] = "deerflow-execution-manifest/v1"
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    deerflow_commit: Literal["ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4"]
    profile_version: Literal["deerflow-container-v1"]
    profile_template_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    build_manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    tool_versions: DeerFlowToolVersions
    egress_policy_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$",
                                           exclude_if=lambda value: value is None)


class CapabilityDeclaration(Contract):
    schema_version: Literal["capability-declaration/v2.1"] = "capability-declaration/v2.1"
    identity: HostIdentity
    model: Text
    tools: list[str] = []
    sessions: Literal["SUPPORTED", "UNAVAILABLE", "UNVERIFIED"]
    subagents: Literal["SUPPORTED", "UNAVAILABLE", "UNVERIFIED"]
    cancel: Literal["SUPPORTED", "COOPERATIVE", "UNAVAILABLE", "UNVERIFIED"]
    resume: Literal["SUPPORTED", "CONTEXT_RESTORE", "UNAVAILABLE", "UNVERIFIED"]
    events: Literal["SUPPORTED", "PARTIAL", "UNAVAILABLE", "UNVERIFIED"]
    workspace: Text
    permission_coverage: Literal["KERNEL_GATEWAY", "PARTIAL", "NONE"]
    permission_gaps: list[str] = []
    usage: Literal["OBSERVED", "UNAVAILABLE"] = "UNAVAILABLE"
    source_refs: list[str] = Field(min_length=1)
    review_note: Literal["未经人工抽验"] = "未经人工抽验"
    execution_manifest: DeerFlowExecutionManifest | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def gaps_required(self):
        if self.permission_coverage != "KERNEL_GATEWAY" and not self.permission_gaps:
            raise ValueError("native permission coverage gaps must be disclosed")
        return self


class EventEnvelope(Contract):
    schema_version: Literal["ceo-event/v2.1"] = "ceo-event/v2.1"
    event_id: Text
    type: Text
    entity_id: Text
    occurred_at: datetime = Field(default_factory=now)
    payload: dict = {}


class RouteProposal(Contract):
    schema_version: Literal["route-proposal/v2.1"] = "route-proposal/v2.1"
    route: Route
    reason: Text
    payload: dict = {}


class SessionInput(Contract):
    harness: Text
    provider_session_id: Text


class MessageInput(Contract):
    session_id: Text
    thread_id: Text
    content: str = Field(min_length=1, max_length=20000)
    dedupe_key: Text


class ResponseInput(Contract):
    session_id: Text
    content: str = Field(min_length=1, max_length=20000)
    proposal: RouteProposal
    dedupe_key: Text
    usage: Usage = Field(default_factory=Usage)


class MemoryCandidate(Contract):
    normalized_key: Text
    statement: str = Field(min_length=1, max_length=10000)
    source_refs: list[dict] = Field(min_length=1)
    sensitivity: Literal["public", "internal", "confidential"] = "internal"
    valid_until: datetime | None = None
    origin: Literal["user", "model", "user_correction"] = "model"


class TeamManifest(Contract):
    schema_version: Literal["team-manifest/v2.1"] = "team-manifest/v2.1"
    project_id: Text
    coordinator_id: Literal["chief-of-staff"] = "chief-of-staff"
    nodes: list[dict]
    tasks: list[dict]
    contracts: list[dict]
    capability: CapabilityDeclaration
    context_policy: Literal["necessary_authorized_snapshot_only"] = "necessary_authorized_snapshot_only"
    review_note: Literal["未经人工抽验"] = "未经人工抽验"


class WorkOrder(Contract):
    schema_version: Literal["attempt-work-order/v2.1"] = "attempt-work-order/v2.1"
    attempt_id: Text
    project_id: Text
    task_id: Text
    node_id: Text
    identity: HostIdentity
    lease_id: Text
    fencing_token: Text
    lease_expires_at: datetime
    responsibility: dict
    charter: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    task_input: dict
    upstream_artifacts: list[dict] = []
    memory_refs: list[dict] = []
    playbook: dict = {}
    grant_refs: list[str] = []
    permission_gaps: list[str] = []
    output_schema: Literal["execution-result/v2.1"] = "execution-result/v2.1"
    stop_conditions: list[str] = ["cancelled", "lease_expired", "budget_exhausted", "permission_denied"]


class ArtifactSubmission(Contract):
    name: Text
    supersedes: Text | None = Field(default=None, exclude_if=lambda value: value is None)
    content: str = Field(min_length=1, max_length=200000)
    content_type: str = "text/plain"


class EvidenceSubmission(Contract):
    artifact_index: int = Field(ge=0)
    statement: Text


class ExecutionResult(Contract):
    schema_version: Literal["execution-result/v2.1"] = "execution-result/v2.1"
    attempt_id: Text
    identity: HostIdentity
    lease_id: Text
    fencing_token: Text
    idempotency_key: Text
    status: Literal["SUBMITTED", "BLOCKED", "FAILED", "CANCELLED"]
    summary: Text
    artifacts: list[ArtifactSubmission] = []
    evidence: list[EvidenceSubmission] = []
    events: list[EventEnvelope] = []
    usage: Usage = Field(default_factory=Usage)
    open_questions: list[str] = []
    memory_candidates: list[MemoryCandidate] = []
    cleanup_status: Literal["CLEANED", "PENDING", "UNAVAILABLE"] = "UNAVAILABLE"
    trace_id: Text


class ReviewSubmission(Contract):
    identity: HostIdentity
    evidence_refs: list[str] = Field(min_length=1)
    findings: list[dict] = []
    unverified: list[str] = []
    conclusion: Literal["PASSED", "UNVERIFIED", "CHANGES_REQUESTED"]
    trace_id: Text
    idempotency_key: Text
    review_note: Literal["未经人工抽验"] = "未经人工抽验"

    @field_validator('findings')
    @classmethod
    def known_severity(cls, findings):
        for item in findings:
            if item.get('severity') not in ('info', 'low', 'medium', 'high', 'blocker', 'critical', 'major', 'minor'):
                raise ValueError('Every finding requires a recognized severity')
        return findings
