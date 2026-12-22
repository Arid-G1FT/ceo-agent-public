"""Map a Kernel Attempt to its thread and one Run on a dedicated loopback gateway."""
import hashlib
import json
import re
from http.client import HTTPConnection
from typing import get_args
from uuid import UUID, uuid5

from packages.contracts.deerflow import DeerFlowEvent, EventKind, EVENT_PAGE_SIZE

RUN_STATUSES = ("pending", "running", "success", "waiting_for_input", "error", "timeout", "interrupted")
RUN_COUNTERS = ("total_input_tokens", "total_output_tokens", "total_tokens", "llm_call_count")
# Local transport ceiling; approved file downloads retain their separate byte limits.
MAX_JSON_RESPONSE_BYTES = 16 * 1024 * 1024


def _is_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _owned(value, attempt_id):
    return (isinstance(value, dict) and value.get("thread_id") == attempt_id
            and isinstance(value.get("metadata"), dict)
            and value["metadata"].get("ceo_agent_attempt_id") == attempt_id)


def _run_receipt(value, attempt_id, expected_run_id=None):
    if (not _owned(value, attempt_id) or not _is_uuid(value.get("run_id"))
            or (expected_run_id is not None and value["run_id"] != expected_run_id)
            or value.get("status") not in RUN_STATUSES
            or any(type(value.get(field)) is not int or value[field] < 0 for field in RUN_COUNTERS)):
        raise ValueError("invalid DeerFlow run receipt")
    return {key: value[key] for key in ("thread_id", "run_id", "status", *RUN_COUNTERS)}


class DeerFlowThreads:
    def __init__(self, port: int):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid loopback port")
        self.port = port

    def create(self, attempt_id: str) -> dict:
        return self._receipt(attempt_id, create=True)

    def resume(self, attempt_id: str) -> dict:
        return self._receipt(attempt_id, create=False)

    def _request(self, method, path, body=None, *, headers=None, status_only=False, byte_limit=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None,
                               {"Content-Type": "application/json", **(headers or {})})
            with connection.getresponse() as response:
                if response.status not in ((202, 204) if status_only else (200, 201)):
                    raise RuntimeError(f"DeerFlow HTTP {response.status}")
                if byte_limit is not None:
                    data = response.read(byte_limit + 1)
                    if len(data) > byte_limit:
                        raise ValueError("Artifact exceeds its recorded byte length")
                    return data
                if status_only:
                    return response.status
                data = response.read(MAX_JSON_RESPONSE_BYTES + 1)
                if len(data) > MAX_JSON_RESPONSE_BYTES:
                    raise ValueError("DeerFlow JSON response exceeds the transport byte limit")
                if response.length:
                    raise ValueError("Incomplete DeerFlow JSON response")
                return json.loads(data)
        finally:
            connection.close()

    def _receipt(self, attempt_id: str, *, create: bool) -> dict:
        if not _is_uuid(attempt_id):
            raise ValueError("expected canonical Attempt UUID")
        marker = {"ceo_agent_attempt_id": attempt_id}
        path = "/api/threads" if create else f"/api/threads/{attempt_id}"
        body = {"thread_id": attempt_id, "metadata": marker} if create else None
        value = self._request("POST" if create else "GET", path, body)
        if (not _owned(value, attempt_id)
                or not isinstance(value.get("created_at"), str) or not value["created_at"]):
            raise ValueError("invalid DeerFlow thread receipt")
        return {"thread_id": attempt_id, "created_at": value["created_at"]}

    def submit_run(self, attempt_id: str, prompt: str, model_name: str) -> dict:
        """Submit or replay this Attempt's single background run with the same logical input."""
        if not all(isinstance(item, str) and item.strip() for item in (prompt, model_name)):
            raise ValueError("expected nonempty prompt and model name")
        self.resume(attempt_id)
        # The gateway compares input but omits model configuration from keyed replay identity.
        message_id = str(uuid5(UUID(attempt_id), model_name))
        body = {
            "input": {"messages": [{"id": message_id, "role": "user", "content": prompt}]},
            "config": {"configurable": {"model_name": model_name}},
            "metadata": {"ceo_agent_attempt_id": attempt_id},
        }
        value = self._request("POST", f"/api/threads/{attempt_id}/runs", body,
                              headers={"Idempotency-Key": attempt_id})
        return _run_receipt(value, attempt_id)

    def get_run(self, attempt_id: str, run_id: str) -> dict:
        if not _is_uuid(attempt_id) or not _is_uuid(run_id):
            raise ValueError("expected canonical Attempt and Run UUIDs")
        value = self._request("GET", f"/api/threads/{attempt_id}/runs/{run_id}")
        return _run_receipt(value, attempt_id, run_id)

    def writer_binding(self, attempt_id):
        if not _is_uuid(attempt_id):
            raise ValueError("Expected canonical Attempt ID")
        return self._request("GET", "/api/ceo-agent/output-binding")

    def pending_input(self, attempt_id):
        """Read a single informational interrupt, excluding native tool approvals."""
        self.resume(attempt_id)
        state = self._request("GET", f"/api/threads/{attempt_id}/state")
        checkpoint = state.get("checkpoint_id")
        interrupts = [item for task in state.get("tasks", []) for item in task.get("interrupts", [])]
        if not _is_uuid(checkpoint) or len(interrupts) != 1:
            raise ValueError("Expected one pending checkpoint input")
        item = interrupts[0]
        if (not isinstance(item, dict) or not re.fullmatch(r"[a-f0-9]{32}", str(item.get("id")))
                or not isinstance(item.get("value"), dict)
                or item["value"].get("kind") not in ("clarification", "ceo_input", "synthetic_scope")):
            raise ValueError("Expected a plain informational checkpoint input")
        return checkpoint, item["id"]

    def submit_resume(self, attempt_id, parent_run, checkpoint, interrupt_id, reply, model_name, key):
        if (not all(_is_uuid(value) for value in (attempt_id, parent_run, checkpoint, key))
                or not re.fullmatch(r"[a-f0-9]{32}", interrupt_id)):
            raise ValueError("Invalid checkpoint continuation identity")
        metadata = {"ceo_agent_attempt_id": attempt_id, "ceo_parent_run_id": parent_run,
                    "ceo_checkpoint_id": checkpoint, "ceo_continuation_key": key}
        # The native gateway reads the checkpoint from the top level when configuring LangGraph.
        body = {"checkpoint_id": checkpoint, "command": {"resume": {interrupt_id: reply}}, "metadata": metadata,
                "config": {"configurable": {"model_name": model_name}}}
        response = self._request("POST", f"/api/threads/{attempt_id}/runs", body, headers={"Idempotency-Key": key})
        run = _run_receipt(response, attempt_id)
        if run["run_id"] == parent_run or not all(response["metadata"].get(k) == v for k, v in metadata.items()):
            raise ValueError("Gateway continuation lineage does not match the authorized checkpoint")
        return run

    def event_page(self, attempt_id: str, run_id: str, after_seq: int) -> list:
        """Read one cursor page from the owned Run. No upstream message content leaves this method."""
        if (not _is_uuid(attempt_id) or not _is_uuid(run_id)
                or type(after_seq) is not int or after_seq < 0):
            raise ValueError("expected canonical Run owner and nonnegative cursor")
        path = f"/api/threads/{attempt_id}/runs/{run_id}/events?limit={EVENT_PAGE_SIZE}"
        if after_seq:
            path += f"&after_seq={after_seq}"
        page = self._request("GET", path)
        if not isinstance(page, list) or len(page) > EVENT_PAGE_SIZE:
            raise ValueError("invalid DeerFlow Run event page")
        events = []
        for row in page:
            if (not isinstance(row, dict) or row.get("thread_id") != attempt_id or row.get("run_id") != run_id
                    or type(row.get("seq")) is not int or row["seq"] <= after_seq
                    or not isinstance(row.get("event_type"), str)
                    or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,32}", row["event_type"])
                    or not isinstance(row.get("created_at"), str) or "content" not in row):
                raise ValueError("invalid DeerFlow event ownership, sequence or metadata")
            after_seq = row["seq"]
            content = row["content"]
            raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, allow_nan=False)
            digest = hashlib.sha256(raw.encode()).hexdigest()
            if row.get("content_sha256") is not None and row["content_sha256"] != digest:
                raise ValueError("DeerFlow event content digest mismatch")
            kind = row["event_type"]
            events.append(DeerFlowEvent(seq=after_seq, event_type=kind if kind in get_args(EventKind) else "other",
                source_type_sha256=hashlib.sha256(kind.encode()).hexdigest(),
                occurred_at=row["created_at"], content_sha256=digest).model_dump(mode="json"))
        return events

    def cancel_run(self, attempt_id: str, run_id: str) -> int:
        """Return the cancellation HTTP receipt. Observe run state and cleanup separately."""
        self.get_run(attempt_id, run_id)
        return self._request("POST", f"/api/threads/{attempt_id}/runs/{run_id}/cancel?wait=true",
                             status_only=True)
