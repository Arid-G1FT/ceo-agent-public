"""Owner-controlled, offline planning inputs. Never accept permissions from a model reply."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from packages.contracts.v2 import Usage as HostUsage
from .staffing import Profile as StaffingProfile

Text = Annotated[str, Field(min_length=1, max_length=2000)]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")]
Cap = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Refs = Annotated[list[Key], Field(min_length=1, max_length=64)]
Positive = Annotated[int, Field(strict=True, ge=1, le=10_000_000)]
Count = Annotated[int, Field(strict=True, ge=0, le=10_000_000)]
Points = Annotated[int, Field(strict=True, ge=0, le=5)]


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


class Material(Form):
    id: Key
    version: Text
    summary: Text
    kind: Literal["FACT", "EXPERIMENT"] = "FACT"


class Expert(Form):
    role: Text
    actor: Cap
    sources: Refs


class Limits(Form):
    requests: Positive
    tokens: Positive


class Budget(Limits):
    cash_micros: Annotated[int, Field(strict=True, ge=0, le=0)]
    max_call_tokens: Positive


class Brief(Form):
    mode: Literal["OFFLINE"]
    lead: Cap
    reviewer: Cap
    executors: list[Cap] = Field(min_length=1, max_length=50)
    experts: list[Expert] = Field(default_factory=list, max_length=16)
    materials: list[Material] = Field(min_length=1, max_length=64)
    quality: Text
    execution_tools: list[Literal["text", "files"]] = Field(min_length=1)
    execution_budget: Limits
    budget: Budget
    expires_at: datetime
    search_until: datetime
    target: Annotated[int, Field(strict=True, ge=1, le=16)]
    max_paths: Annotated[int, Field(strict=True, ge=1, le=16)]
    duplicate_limit: Annotated[int, Field(strict=True, ge=1, le=16)]
    roundtable: StrictBool
    panel_policy: Literal["EVIDENCE_V2"] | None = None
    staffing: StaffingProfile | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def valid(self):
        sources = {m.id for m in self.materials}
        people = [self.lead, self.reviewer, *(e.actor for e in self.experts)]
        if (not self.expires_at.tzinfo or not self.search_until.tzinfo or self.search_until > self.expires_at
                or self.budget.max_call_tokens > self.budget.tokens or self.budget.requests > 256
                or len(people) != len(set(people)) or self.reviewer in self.executors
                or len(sources) != len(self.materials) or len(set(self.executors)) != len(self.executors)
                or any(not set(e.sources) <= sources for e in self.experts)):
            raise ValueError("invalid pilot boundary")
        return self


class Usage(Form):
    input_tokens: Count
    output_tokens: Count
    cash_micros: Count
    ref: Key


class DotReturn(Form):
    name: Text
    request_ref: Key
    ticket: Key
    kind: Literal["TRIAGE", "PROPOSE"]


class ImportedUsage(HostUsage):
    """Native host reasoning only. No billed Provider dispatch through the Kernel."""
    ref: Key
    cash_micros: Literal[0] = 0
    from_dot: DotReturn | None = Field(default=None, exclude_if=lambda value: value is None)


class Baseline(Form):
    summary: Text
    mechanisms: list[Text] = Field(min_length=1, max_length=32)
    rationale: Text
    evidence: Refs
    risks: list[Text] = Field(min_length=1, max_length=16)


class Idea(Form):
    problem: Text
    mechanism: Text
    mechanism_key: Text
    novelty: Text
    hypothesis: Text
    effect: Text
    value: Text
    delta: Text
    experiment: Text
    evidence: Refs
    parents: list[Key] = Field(default_factory=list, max_length=2)


class Assessment(Form):
    novelty: Points
    difference: Points
    logic: Points
    clarity: Points
    value: Points
    feasibility: Points
    matches_baseline: StrictBool
    different_from: dict[Key, StrictBool]
    evidence: Refs
    reason: Text
    reconsider: Text
    repair_focus: Literal["logic", "clarity", "value", "feasibility"] | None = None
    refine: StrictBool = False
    counterexample: Text | None = None


class BlindVote(Form):
    winner: Literal["FIRST", "SECOND", "TIE"]
    reason: Text
    evidence: Refs


class TestedAssessment(Assessment):
    verdict: Literal["REFUTED", "UNRESOLVED", "SURVIVES"]
    explanation: Text


class Invite(Form):
    actor: Cap
    need: Text
    source: Key


class Triage(Form):
    reason: Literal["SKIP", "GAP", "CONFLICT", "CONCENTRATED"]
    question: Text
    rationale: Text
    evidence: Refs
    critical: StrictBool = False
    invites: list[Invite] = Field(max_length=16)


class Note(Form):
    position: Text
    challenge: Text
    issue: Literal["FACT", "TEST", "CEO"]
    blocking: StrictBool = False
    evidence: Refs
    reopen: Text
    idea: Idea | None = None


class PeerPoint(Form):
    area: Literal["content", "interface", "service", "workflow", "storage", "testing", "permissions"]
    method: Literal["extend", "template", "map", "validate", "isolate", "round_trip", "stepwise", "rollback"]
    criterion: Literal["consistency", "usability", "accuracy", "recovery", "independence", "access", "traceability"]


class PeerNote(Note):
    peer_summary: PeerPoint


class Debate(Note):
    action: Literal["QUESTION", "SUPPORT", "COUNTER", "COMBINE", "PIVOT"]
    targets: list[Key] = Field(default_factory=list, max_length=2)


class Challenge(Debate):
    action: Literal["COUNTER", "PIVOT"]
    targets: list[Key] = Field(min_length=1, max_length=1)
    condition: Text
    expected: Text
    test: Text


class Assignment(Form):
    receiver: Cap
    directions: list[Key] = Field(max_length=16)
    handoff: Text
    continuing: StrictBool


class Proposal(Form):
    plan: dict
    assignments: dict[Key, Assignment]
    decisions: dict[Key, Text]
    expected_gain: Text
    experiment: Text
    risks: list[Text] = Field(min_length=1, max_length=16)
    ask: Text
    evidence: Refs


class RiskReview(Form):
    failure_mode: Text
    recovery_check: Text
    evidence: Refs


class Review(Form):
    risk_review: RiskReview | None = Field(default=None, exclude_if=lambda v: v is None)
    proposal: Cap
    verdict: Literal["ACCEPT", "RETURN"]
    originals_verified: StrictBool
    boundary_verified: StrictBool
    budget_verified: StrictBool
    evidence: Refs
    reason: Text


class Feedback(Form):
    id: Key
    task_id: Key
    trigger: Literal["CLARIFY", "OUTCOME", "COUNTEREXAMPLE", "NEW_EVIDENCE", "UPSTREAM_CHANGED", "REWORK"]
    condition: Text
    effect: Text
    outcome: Literal["PASSED", "FAILED", "UNMEASURED"]
    evidence: Refs
    artifact: Key | None = None


class Update(Form):
    description: Text
    receiver: Cap
    continuing: StrictBool = False
    tools: list[Literal["text", "files"]] = Field(min_length=1, max_length=2)
    read: list[Text] | None = Field(default=None, max_length=100, exclude_if=lambda v: v is None)
    write: list[Text] | None = Field(default=None, max_length=100, exclude_if=lambda v: v is None)
    retest: Text
    handoff: Text


class Change(Form):
    updates: dict[Key, Update]
    evidence: Refs
    reason: Text
