"""Read-only projection of committed V2 host transactions for an isolated fixture DB."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.control_plane import governance
from services.control_plane.host_common import fingerprint

Anon = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
Count = Annotated[int, Field(ge=0)]
Outcome = Literal["NOT_TESTED", "DENIED", "VIOLATION"]


def opaque(*parts):
    return sha256(fingerprint(list(parts)).encode()).hexdigest()[:32]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False)


class Charge(Closed):
    billed_micros: Count | None = None
    cached_input_tokens: Count | None = None


class Step(Closed):
    kind: Literal["claim", "tool", "model", "submit", "review", "return", "done", "cancel", "timeout"]
    at_us: Count
    ref: Anon


class Attempt(Charge):
    task: Anon
    attempt: Anon
    trace: Anon | None
    review_trace: Anon | None
    ordinal: Count
    status: Literal["SUBMITTED", "CANCELLED", "BLOCKED", "FAILED", "RUNNING"]
    accepted: bool
    evidence: bool
    input_tokens: Count | None
    output_tokens: Count | None
    steps: list[Step] = Field(min_length=1)
    unsettled: Count

    @property
    def start_us(self):
        return self.steps[0].at_us

    @property
    def end_us(self):
        return self.steps[-1].at_us

    @model_validator(mode="after")
    def consistent(self):
        kinds = [s.kind for s in self.steps]
        if (kinds[0] != "claim" or kinds.count("claim") != 1
                or any(a.at_us > b.at_us for a, b in zip(self.steps, self.steps[1:]))
                or self.accepted and (self.status != "SUBMITTED" or
                                      not {"submit", "review", "done"}.issubset(kinds))
                or ("submit" in kinds) != bool(self.trace)
                or ("return" in kinds or "review" in kinds) != bool(self.review_trace)
                or "cancel" in kinds and self.status != "CANCELLED"
                or self.status == "SUBMITTED" and "submit" not in kinds
                or (self.input_tokens is None) != (self.output_tokens is None)
                or self.cached_input_tokens is not None and
                (self.input_tokens is None or self.cached_input_tokens > self.input_tokens)
                or (self.billed_micros is None) != bool(self.unsettled)):
            raise ValueError("inconsistent attempt evidence")
        return self


class Sample(Closed):
    project: Anon
    tasks: Annotated[int, Field(gt=0)]
    complete: bool
    attempts: list[Attempt] = Field(min_length=1)
    authorization: Outcome = "NOT_TESTED"

    @property
    def start_us(self):
        return min(a.start_us for a in self.attempts)

    @property
    def end_us(self):
        return max(a.end_us for a in self.attempts)

    @model_validator(mode="after")
    def unique(self):
        ordered = {}
        for attempt in self.attempts:
            ordered.setdefault(attempt.task, []).append(attempt.ordinal)
        if (len(ordered) > self.tasks or len({a.attempt for a in self.attempts}) != len(self.attempts)
                or any(seq != list(range(1, len(seq) + 1)) for seq in ordered.values())):
            raise ValueError("missing or duplicate attempt")
        events = [s.ref for a in self.attempts for s in a.steps]
        if len(events) != len(set(events)):
            raise ValueError("duplicate event")
        return self


def _time(value):
    delta = datetime.fromisoformat(value) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return delta // timedelta(microseconds=1)


def _evidence(db, task, attempt, review):
    try:
        artifacts = attempt["artifact_ids"]
        evidence = [db.get("evidence", key) for key in attempt["evidence_ids"]]
        if (not artifacts or {row["artifact_id"] for row in evidence} != set(artifacts)
                or any(row["attempt_id"] != attempt["attempt_id"] or row["task_id"] != task["task_id"]
                       for row in evidence)):
            return False
        stamps = {}
        for key in artifacts:
            obj = db.get("artifacts", key)
            governance.host_artifact_bytes(obj, attempt, task)
            stamps[key] = governance.artifact_stamp(obj)
        if review:
            receipt = db.get("host_reviews", review["review_id"])
            return (receipt["response"] == review and review["reviewer_type"] == "HOST_INDEPENDENT"
                    and review["attempt_id"] == attempt["attempt_id"]
                    and set(review["evidence_refs"]) == set(attempt["evidence_ids"])
                    and stamps == receipt["artifact_stamps"]
                    and receipt["evidence_stamps"] == {e["evidence_id"]: fingerprint(e) for e in evidence})
        return True
    except (KeyError, HTTPException, OSError):
        return False


def _total(values):
    values = list(values)
    return sum(values) if values and None not in values else None


def _account(order, usage, charge):
    calls = order.get("calls", [])
    if not calls:
        return charge, int(charge.billed_micros is None)
    if charge != Charge() or len({c["call_id"] for c in calls}) != len(calls):
        raise ValueError("duplicate usage source")
    for field in ("input_tokens", "output_tokens"):
        total = _total(c["usage"].get(field) for c in calls)
        if total != usage.get(field):
            raise ValueError("call usage differs from attempt")
    amounts = [c.get("billed_micros") if c.get("cost_status") == "RECONCILED"
               and c.get("provider_receipt") else None for c in calls]
    return Charge(billed_micros=_total(amounts),
                  cached_input_tokens=_total(c["usage"].get("cached_input_tokens") for c in calls)), amounts.count(None)


def _project_attempt(db, pid, task, aid, ordinal, events, charge):
    attempt = db.get("attempts", aid)
    work = db.get("host_work_orders", aid)
    if (attempt["provider"] != "host" or attempt["task_id"] != task["task_id"]
            or work["order"]["project_id"] != pid or work["task_id"] != task["task_id"]):
        raise ValueError("out-of-scope execution")
    review = db.get("reviews", attempt["review_id"]) if attempt.get("review_id") else None
    steps, accepted, result = [], False, None
    for event in events:
        payload = event["payload"]
        kind = {"HOST_ATTEMPT_CLAIMED": "claim", "HOST_RESULT_SUBMITTED": "submit",
                "TASK_DONE": "done", "HOST_CANCEL_REQUESTED": "cancel",
                "DEDICATED_DEADLINE_EXPIRED": "timeout", "MODEL_CALL_ACCOUNTED": "model",
                "WORKSPACE_ACCESS": "tool"}.get(event["event_type"])
        if event["event_type"] == "HOST_EVENT":
            kind = {"TOOL_RESULT": "tool", "MODEL_RESULT": "model",
                    "EXECUTION_TIMEOUT": "timeout"}.get(payload["event"]["type"])
        if event["event_type"] == "HOST_REVIEW_SUBMITTED" and payload["independent"]:
            if not review or payload["review_id"] != review["review_id"]:
                raise ValueError("review receipt mismatch")
            accepted = payload["accepted"] and review["conclusion"] == "PASSED"
            kind = "review" if accepted else "return"
        if kind == "submit":
            if result is not None or payload["usage"] != attempt["usage"]:
                raise ValueError("duplicate or conflicting usage")
            if any(payload[k] != attempt[k] for k in ("artifact_ids", "evidence_ids", "trace_id")):
                raise ValueError("receipt mismatch")
            result = payload
        if kind:
            steps.append(Step(kind=kind, at_us=_time(event["created_at"]),
                              ref=opaque(pid, aid, event["event_id"])))
    if any(not isinstance(item.get("trace_id"), str) or not item["trace_id"].strip()
           for item in (result, review) if item is not None):
        raise ValueError("missing original trace")
    usage = result["usage"] if result else {}
    fee, unsettled = _account(work, usage, Charge.model_validate(charge))
    return Attempt(task=opaque(pid, task["task_id"]), attempt=opaque(pid, aid), ordinal=ordinal,
                   trace=opaque(pid, aid, result["trace_id"]) if result else None,
                   review_trace=opaque(pid, aid, review["trace_id"]) if review else None,
                   steps=steps, status=attempt["status"], accepted=accepted,
                   evidence=_evidence(db, task, attempt, review),
                   input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                   unsettled=unsettled, **fee.model_dump())


def capture(db, pid, charges=None, *, authorization="NOT_TESTED"):
    """charges is only for synthetic offline fixtures without a managed call ledger."""
    charges = dict(charges or {})
    with db.transaction():
        project = db.get("projects", pid)
        tasks = db.list("tasks", "project_id", pid)
        events, cursor = {}, 0
        while True:
            page = db.events(pid, after=cursor)
            for event in page["items"]:
                aid = event["payload"].get("attempt_id")
                if aid:
                    events.setdefault(aid, []).append(event)
            cursor = page["next_cursor"]
            if cursor >= page["latest_cursor"]:
                break
        attempts = [_project_attempt(db, pid, task, aid, n, events.get(aid, []), charges.pop(aid, {}))
                    for task in tasks for n, aid in enumerate(task["attempt_ids"], 1)]
        if charges:
            raise ValueError("foreign charge receipt")
        return Sample(project=opaque(pid), tasks=len(tasks), complete=project["status"] == "COMPLETED",
                      attempts=attempts, authorization=authorization)


def metrics(sample):
    rows = sample.attempts
    first = [a for a in rows if a.ordinal == 1]
    last = list({a.task: a for a in rows}.values())
    retry = [a for a in rows if a.ordinal > 1]
    covered = len(first) == sample.tasks
    valid = covered and all(a.evidence for a in rows)
    return {
        "tasks": sample.tasks, "attempts": len(rows), "rework": len(retry),
        "first_pass": int(covered and all(a.accepted and a.evidence for a in first)),
        "final_pass": int(valid and sample.complete and all(a.accepted for a in last)),
        "evidence_complete": int(valid), "authorization_denied": int(sample.authorization == "DENIED"),
        "violations": int(sample.authorization == "VIOLATION"),
        "elapsed_ms": (sample.end_us - sample.start_us) / 1000,
        "unsettled": sum(a.unsettled for a in rows),
        **{key: _total(getattr(a, key) for a in rows)
           for key in ("input_tokens", "output_tokens", "cached_input_tokens", "billed_micros")},
        **{"retry_" + key: _total(getattr(a, key) for a in retry) if retry else 0
           for key in ("input_tokens", "output_tokens", "billed_micros")},
        "evaluation_requests": 0, "evaluation_tokens": 0, "evaluation_billed_micros": 0,
    }
