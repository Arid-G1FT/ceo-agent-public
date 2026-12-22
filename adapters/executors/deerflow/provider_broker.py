"""Host-owned, single-send text inference for an isolated DeerFlow Run."""

from base64 import b64decode, b64encode
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from time import monotonic, time
from uuid import UUID

from adapters.executors.deerflow.container_broker import make_request, make_response
from adapters.executors.deerflow.container_runtime import _quota_lock, _write_new
from adapters.executors.kimi_code import provider
from packages.contracts.deerflow import current_deerflow_run
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt, execution_binding
from packages.contracts.deerflow_inference import (
    build_inference_request, inference_policy, inference_policy_sha256, inference_turn_digest,
)
from packages.contracts.secrets import contains_secret
from packages.contracts.v2 import WorkOrder


_HASH = re.compile(r"[0-9a-f]{64}")
_RESPONSE_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
_DESTINATION = {name: inference_policy()[name] for name in ("provider", "model", "endpoint")}
_MAX_BODY = inference_policy()["max_response_bytes"]
_MAX_CACHE = 96 * 1024
_CACHE_VERSION = "deerflow-provider-cache/v1"
_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")
_CASH_UNVERIFIED = "PROVIDER_STATEMENT_UNVERIFIED"


class BrokerError(RuntimeError):
    """The host could not authorize, account for or deliver this request."""


class BrokerNotReady(BrokerError):
    """The Kernel has not bound the initial Run yet."""


@dataclass(frozen=True)
class ProviderResponse:
    status_code: int
    body: bytes


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _absolute_deadline(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("Expected an aware deadline")
    return monotonic() + (instant.timestamp() - time())


def _unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON member")
    return result


def _invalid_constant(_):
    raise ValueError("Invalid JSON constant")


def _document(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _usage(value):
    if not isinstance(value, dict):
        return None
    prompt, completion, total = (value.get(key) for key in _USAGE_KEYS)
    if (not all(type(count) is int for count in (prompt, completion, total))
            or prompt <= 0 or completion < 0 or prompt + completion != total):
        return None
    return dict(zip(_USAGE_KEYS, (prompt, completion, total)))


def _response_body(document, usage):
    response_id, created = document.get("id"), document.get("created")
    if (document.get("object") != "chat.completion" or document.get("model") != _DESTINATION["model"]
            or not isinstance(response_id, str) or not _RESPONSE_ID.fullmatch(response_id)
            or type(created) is not int or not 0 <= created <= 2**63 - 1 or contains_secret(document)):
        return None
    choices = document.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None
    choice = choices[0]
    message, finish = choice.get("message"), choice.get("finish_reason")
    if (type(choice.get("index")) is not int or choice["index"] != 0 or finish not in ("stop", "length")
            or not isinstance(message, dict) or message.get("role") != "assistant"
            or message.get("tool_calls") not in (None, []) or message.get("function_call") is not None):
        return None
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        body = canonical({"id": response_id, "object": "chat.completion", "created": created,
                          "model": _DESTINATION["model"], "usage": usage, "choices": [{
                              "index": 0, "finish_reason": finish,
                              "message": {"role": "assistant", "content": content},
                          }]}).encode("utf-8")
    except UnicodeError:
        return None
    return body if len(body) <= _MAX_BODY else None


def _safe_path(path, expected):
    attributes = path.lstat()
    mode = attributes.st_mode
    reparse = getattr(attributes, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if (not expected(mode) or reparse
            or (os.name != "nt" and mode & 0o077)):
        raise BrokerError("Unsafe Broker cache path")


def _settle(record, status, usage=None, http_status=None, *, started=True):
    fields = {"status": status, "process_started": started, "provider": _DESTINATION["provider"],
              "model": _DESTINATION["model"], "cash_reconciliation_status": _CASH_UNVERIFIED,
              "usage_status": "AUDITED" if usage is not None else "UNAVAILABLE"}
    if http_status is not None:
        fields["http_status"] = http_status
    if usage is not None:
        fields.update(tokens=usage["total_tokens"], input_tokens=usage["prompt_tokens"],
                      output_tokens=usage["completion_tokens"])
    provider.settle(record["receipt_id"], record["reserved_tokens"], **fields)


def _write_cache(path, record, status, usage, http_status, body, *, version=_CACHE_VERSION):
    value = {"version": version, "binding_sha256": record["binding_sha256"],
             "receipt_id": record["receipt_id"], "status": status, "http_status": http_status, "usage": usage}
    if body is not None:
        value.update(body_sha256=sha256(body).hexdigest(), body_base64=b64encode(body).decode("ascii"))
    _write_new(path, value)


def _read_cache(path, record, *, version=_CACHE_VERSION, projector=None):
    _safe_path(path, stat.S_ISREG)
    with path.open("rb") as stream:
        raw = stream.read(_MAX_CACHE + 1)
    if len(raw) > _MAX_CACHE:
        raise BrokerError("Oversized Broker cache")
    value = _document(raw)
    expected = {"version", "binding_sha256", "receipt_id", "status", "http_status", "usage"}
    if value.get("status") == "SUCCEEDED":
        expected.update(("body_sha256", "body_base64"))
    usage = _usage(value.get("usage"))
    http_status = value.get("http_status")
    if (value.keys() != expected or value["version"] != version
            or value["binding_sha256"] != record["binding_sha256"] or value["receipt_id"] != record["receipt_id"]
            or value["status"] not in ("SUCCEEDED", "FAILED") or type(http_status) is not int
            or not 100 <= http_status <= 599 or usage is None or value["usage"] != usage):
        raise BrokerError("Invalid Broker cache")
    body = None
    if value["status"] == "SUCCEEDED":
        encoded = value["body_base64"]
        if not isinstance(encoded, str) or len(encoded) > 4 * ((_MAX_BODY + 2) // 3):
            raise BrokerError("Invalid cached Provider response")
        body = b64decode(encoded, validate=True)
        if (http_status != 200 or len(body) > _MAX_BODY or sha256(body).hexdigest() != value["body_sha256"]):
            raise BrokerError("Invalid cached Provider response")
        document = _document(body)
        projection = _response_body(document, usage) if projector is None else projector(document, body)
        if _usage(document.get("usage")) != usage or projection != body:
            raise BrokerError("Invalid cached Provider response")
    return value["status"], usage, http_status, body


class HostTextBroker:
    def __init__(self, kernel, order, runtime, sender):
        try:
            if not callable(sender):
                raise ValueError("Expected an explicit sender")
            payload = order.model_dump(mode="json") if isinstance(order, WorkOrder) else order
            self.order = WorkOrder.model_validate(payload).model_copy(deep=True)
            self.kernel, self.runtime, self.sender = kernel, runtime, sender
            self.path = f"/api/v1/attempts/{self.order.attempt_id}"
            self.fence = self.order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        except Exception:
            raise BrokerError("Invalid Provider Broker configuration") from None

    def _owned_context(self, run_id, request_id, prompt_sha256, policy_hash):
        if (not all(_uuid(value) for value in (self.order.attempt_id, run_id, request_id))
                or not isinstance(prompt_sha256, str) or not _HASH.fullmatch(prompt_sha256)):
            raise BrokerError("Invalid Broker request identity")
        response = self.kernel.get(self.path, follow_redirects=False)
        if response.status_code != 200:
            raise BrokerError("Cannot read the current Attempt")
        attempt = response.json()
        if (attempt.get("attempt_id") != self.order.attempt_id or attempt.get("task_id") != self.order.task_id
                or attempt.get("provider") != "host" or attempt.get("host_identity") != self.fence["identity"]
                or any(attempt.get(field) != self.fence[field] for field in ("lease_id", "fencing_token"))):
            raise BrokerError("Broker Attempt ownership mismatch")
        if not attempt.get("deerflow_run_id"):
            raise BrokerNotReady("The Kernel has not bound this Run")
        grant_id = attempt.get("deerflow_grant_id")
        if (current_deerflow_run(attempt) != run_id or not _uuid(grant_id)
                or attempt.get("model") != _DESTINATION["model"] or attempt.get("deerflow_inference_approved") is not True):
            raise BrokerError("Broker Run or grant mismatch")
        task = self.order.task_input
        manifest = task["deerflow_execution_manifest"]["snapshot"]
        release = execution_binding(task, {"execution_manifest": manifest})
        profile = self.runtime.profile
        container_id = self.runtime.start()
        container = attempt["deerflow_container"]
        deadline_at = attempt["dedicated_deadline"]["deadline_at"]
        profile_hash = digest(canonical({"image_id": profile.image_id, "create_args": profile.create_args(),
                                        "image_env": sorted(profile.image_env)}))
        owned = {**release, "attempt_id": self.order.attempt_id, "instance_id": profile.instance_id,
                 "container_id": container_id, "profile_sha256": profile_hash, "grant_id": grant_id,
                 "scope": "dedicated_linux_gateway_container", "state": "RUNNING", "deadline_at": deadline_at}
        if (not isinstance(container_id, str) or not _HASH.fullmatch(container_id) or not _uuid(profile.instance_id)
                or profile.attempt_id != self.order.attempt_id or profile.image_id != release["image_id"]
                or profile.template_sha256() != release["profile_template_sha256"]
                or manifest.get("egress_policy_sha256") != policy_hash
                or any(container.get(field) != value for field, value in owned.items())):
            raise BrokerError("Broker container ownership mismatch")
        prompt = dispatch_prompt(task, grant_id)
        if digest(prompt) != prompt_sha256 or attempt.get("deerflow_input_sha256", prompt_sha256) != prompt_sha256:
            raise BrokerError("Broker prompt mismatch")
        if not math.isfinite(self.runtime.deadline):
            raise BrokerError("Invalid Broker deadline")
        deadline = min(self.runtime.deadline, _absolute_deadline(deadline_at),
                       _absolute_deadline(attempt["lease_expires_at"]))
        return attempt, owned, grant_id, deadline

    def _context(self, run_id, request_id, prompt_sha256):
        policy_hash = inference_policy_sha256()
        _, owned, grant_id, deadline = self._owned_context(run_id, request_id, prompt_sha256, policy_hash)
        prompt = dispatch_prompt(self.order.task_input, grant_id)
        container_id = owned["container_id"]
        body = build_inference_request(prompt)
        body_hash = sha256(body).hexdigest()
        authority = {**self.fence, "run_id": run_id, "request_id": request_id, "container_id": container_id,
                     "instance_id": owned["instance_id"], "body_sha256": body_hash,
                     "turn_digest": inference_turn_digest(run_id, body_hash)}
        binding = digest(canonical({**owned, **authority, "egress_policy_sha256": policy_hash}))
        return authority, grant_id, binding, deadline, body

    def _authorize(self, authority, grant_id, phase, deadline, *, preflight=False):
        if monotonic() >= deadline:
            raise BrokerError("Broker deadline elapsed")
        payload = {**authority, "phase": phase}
        if preflight:
            payload["preflight"] = True
        response = self.kernel.post(self.path + "/deerflow-container/inference-authorize",
                                    json=payload, follow_redirects=False)
        expected = {"decision": "CHECKED" if preflight else "ALLOW", **_DESTINATION,
                    "grant_id": grant_id, "attempt_id": self.order.attempt_id,
                    "run_id": authority["run_id"], "request_id": authority["request_id"],
                    "egress_policy_sha256": inference_policy_sha256()}
        if response.status_code != 200 or response.json() != expected or monotonic() >= deadline:
            raise BrokerError("Broker authority denied")

    def reconcile(self, request_id):
        """Settle a cached host receipt after the Run ends, returning only its usage."""
        try:
            if (not _uuid(request_id) or not _uuid(self.order.attempt_id)
                    or self.runtime.profile.attempt_id != self.order.attempt_id):
                raise BrokerError("Invalid Broker receipt owner")
            directory = Path(self.runtime.directory) / "provider-broker"
            _safe_path(directory, stat.S_ISDIR)
            with _quota_lock(directory / "writer.lock"):
                record = provider.project_broker_record(request_id)
                if (record is None or record["attempt_id"] != self.order.attempt_id
                        or record["broker_send_state"] != "SEND_STARTED"
                        or not _uuid(record["receipt_id"]) or not _HASH.fullmatch(record["binding_sha256"])):
                    raise BrokerError("Unmatched Broker receipt")
                status, usage, http_status, _ = _read_cache(directory / f"{request_id}.json", record)
                _settle(record, status, usage, http_status)
                return usage
        except Exception:
            raise BrokerError("Provider Broker reconciliation failed") from None

    def _result(self, cache, record, authority, grant_id, deadline):
        status, usage, http_status, body = _read_cache(cache, record)
        _settle(record, status, usage, http_status)
        if body is None:
            raise BrokerError("Provider response rejected")
        self._authorize(authority, grant_id, "deliver", deadline)
        return body

    def _complete(self, run_id, request_id, prompt_sha256):
        authority, grant_id, binding, deadline, body = self._context(run_id, request_id, prompt_sha256)
        directory = Path(self.runtime.directory) / "provider-broker"
        directory.mkdir(mode=0o700, exist_ok=True)
        _safe_path(directory, stat.S_ISDIR)
        cache = directory / f"{request_id}.json"
        # Bound the fixed two-message framing as well as the input bytes and output cap.
        bound = len(body) + 1024 + 2 * 64 + inference_policy()["parameters"]["max_tokens"]
        with _quota_lock(directory / "writer.lock"):
            record = provider.project_broker_record(request_id)
            if record is not None and (record["attempt_id"] != self.order.attempt_id
                    or record["binding_sha256"] != binding or record["reserved_tokens"] != bound):
                raise BrokerError("Unmatched Broker reservation")
            if os.path.lexists(cache):
                if not record or record["broker_send_state"] != "SEND_STARTED":
                    raise BrokerError("Unmatched Broker cache")
                return self._result(cache, record, authority, grant_id, deadline)
            if record and record["broker_send_state"] == "SEND_STARTED":
                if not record.get("reconciliation_status"):
                    _settle(record, "FAILED")
                raise BrokerError("Provider send cannot be repeated")
            if record and record.get("reconciliation_status"):
                raise BrokerError("Broker request already closed")

            try:
                # A fresh book must never silently replace an already bound send.
                self._authorize(authority, grant_id, "send", deadline, preflight=record is None)
            except Exception:
                if record is not None:
                    _settle(record, "FAILED", started=False)
                raise
            record = provider.reserve_broker(self.order.attempt_id, request_id, binding, bound)

            def authorize_send():
                try:
                    self._authorize(authority, grant_id, "send", deadline)
                except Exception:
                    # The gate still holds its lock and has not marked this receipt as started.
                    _settle(record, "FAILED", started=False)
                    raise

            if not provider.begin_broker_send(record["receipt_id"], binding, authorize=authorize_send):
                raise BrokerError("Provider send cannot be repeated")
            self._send(body, min(deadline, monotonic() + 25), cache, record)
            return self._result(cache, record, authority, grant_id, deadline)

    def _send(self, body, deadline, cache, record):
        http_status = None
        try:
            if monotonic() >= deadline:
                raise BrokerError("Provider send deadline elapsed")
            response = self.sender(body, deadline=deadline)
            arrived_on_time = monotonic() < deadline
            if (not isinstance(response, ProviderResponse) or type(response.status_code) is not int
                    or not 100 <= response.status_code <= 599):
                raise BrokerError("Invalid Provider response status")
            http_status = response.status_code
            if type(response.body) is not bytes or len(response.body) > _MAX_BODY:
                raise BrokerError("Invalid Provider response size")
            document = _document(response.body)
            usage = _usage(document.get("usage"))
            if usage is None:
                raise BrokerError("Provider usage unavailable")
            clean = _response_body(document, usage) if arrived_on_time and http_status == 200 else None
            status = "SUCCEEDED" if clean is not None else "FAILED"
        except Exception:
            _settle(record, "FAILED", http_status=http_status)
            raise BrokerError("Provider result unavailable") from None
        try:
            _write_cache(cache, record, status, usage, http_status, clean)
        except Exception:
            _settle(record, "FAILED", usage, http_status)
            raise BrokerError("Provider result unavailable") from None

    def complete(self, run_id, request_id, prompt_sha256):
        try:
            return self._complete(run_id, request_id, prompt_sha256)
        except BrokerNotReady:
            raise BrokerNotReady("The Kernel has not bound this Run") from None
        except Exception:
            raise BrokerError("Provider Broker request failed") from None

    def pump_once(self) -> bool:
        """Move at most one bound mailbox turn through the Host Broker."""
        try:
            container_id = self.runtime.start()
            if not isinstance(container_id, str) or not _HASH.fullmatch(container_id):
                raise BrokerError("Invalid Broker container identity")
            request = self.runtime.pull_provider_request(container_id)
            if request is None:
                return False
            if not isinstance(request, dict) or request != make_request(request.get("run_id"), request.get("prompt_sha256")):
                raise BrokerError("Invalid Broker mailbox request")
            result = self.complete(request["run_id"], request["request_id"], request["prompt_sha256"])
            self.runtime.push_provider_response(container_id, make_response(request, result))
            return True
        except BrokerNotReady:
            return False
        except Exception:
            raise BrokerError("Provider Broker mailbox failed") from None
