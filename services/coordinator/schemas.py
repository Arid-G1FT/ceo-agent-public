from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError, model_validator

from packages.contracts.v2 import Contract, MessageInput, Text, Usage


class InspectionRef(Contract):
    project_id: Text
    task_id: Text
    attempt_id: Text
    review_id: Text


class ConversationMessage(MessageInput):
    inspection_for: InspectionRef | None = Field(default=None, exclude_if=lambda value: value is None)


class ThreadInput(Contract):
    session_id: Text
    title: str = Field(default='新对话', min_length=1, max_length=200)


class ProfilePatch(Contract):
    timezone: Text | None = None
    proactive_mode: Literal['observe', 'assist'] | None = None
    preferences: dict[str, str] | None = None


class Correction(Contract):
    statement: str = Field(min_length=1, max_length=10000)
    expected_version: int = Field(ge=1)
    source_refs: list[dict] = Field(min_length=1)


class DirectPayload(Contract):
    pass


class MemoryPayload(Contract):
    query: str = ''


class ToolPayload(Contract):
    tool: Text
    project_id: str | None = None


class ProjectPayload(Contract):
    title: Text
    goal: Text
    constraints: list[str] = []
    expected_deliverables: list[str] = []
    plan: dict | None = None


class SchedulePayload(Contract):
    title: Text
    due_at: datetime
    project_id: str | None = None


class DecisionPayload(Contract):
    project_id: Text
    reason: Text
    requested_action: dict


class TriggerInput(Contract):
    kind: Literal['message', 'schedule', 'manual']
    dedupe_key: Text
    source_id: Text
    fingerprint: Text
    due_at: datetime | None = None
    force: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def manual_force_only(self):
        if self.force and self.kind != 'manual':
            raise ValueError('Only explicit manual triggers may force a recheck')
        return self


class WatchdogInput(Contract):
    stale_seconds: int = Field(default=300, ge=30, le=86400)


class OpenItemInput(Contract):
    title: Text
    source_refs: list[dict] = Field(min_length=1)
    project_id: str | None = None


class SchedulePatch(Contract):
    status: Literal['ACTIVE', 'PAUSED']


class TriggerClaim(Contract):
    trigger_id: Text
    session_id: Text
    thread_id: Text
    dedupe_key: Text
    lease_seconds: int = Field(default=300, ge=10, le=3600)


class TriggerAssessment(Contract):
    session_id: Text
    lease_id: Text
    fencing_token: Text
    expected_version: int = Field(ge=1)
    dedupe_key: Text
    outcome: Literal['SILENT', 'REPORT', 'DECISION']
    reason: str = Field(min_length=1, max_length=2000)
    content: str | None = Field(default=None, min_length=1, max_length=20000)
    source_refs: list[dict] = Field(min_length=1, max_length=500)
    usage: Usage = Field(default_factory=Usage)
    trace_id: Text
    decision: DecisionPayload | None = None

    @model_validator(mode='after')
    def outcome_fields(self):
        if (self.outcome == 'REPORT') != (self.content is not None):
            raise ValueError('Only REPORT requires content')
        if (self.outcome == 'DECISION') != (self.decision is not None):
            raise ValueError('Only DECISION requires a decision proposal')
        return self


def validate_route(proposal):
    models = {'direct_answer': DirectPayload, 'memory_query': MemoryPayload, 'tool_call': ToolPayload, 'project': ProjectPayload, 'schedule': SchedulePayload, 'decision': DecisionPayload}
    try:
        payload = models[proposal.route].model_validate(proposal.payload).model_dump(mode='json', exclude_none=True)
    except ValidationError:
        raise HTTPException(422, 'Invalid route payload') from None
    if proposal.route == 'tool_call' and payload['tool'] not in ('status', 'briefing', 'artifacts'):
        raise HTTPException(403, 'Tool denied; read-only whitelist required')
    if proposal.route == 'schedule':
        from services.coordinator.core import utc
        utc(payload['due_at'])
    if proposal.route == 'decision':
        action = payload['requested_action']
        if any(key in action for key in ('approved', 'grant', 'status', 'execute')):
            raise HTTPException(403, 'Decision may request, never approve or execute')
    return payload
