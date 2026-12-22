"""Bounded, single-turn Broker mailbox shared by the container entry and model."""

from base64 import b64decode, b64encode
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from uuid import UUID, uuid5


MODEL = "deepseek-v4-pro"
MAX_ENVELOPE_BYTES = 96 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
_MAX_PROMPT_BYTES = 8192
_REQUEST = "provider-request.json"
_RESPONSE = "provider-response.json"
_BINDING = {"run_id", "request_id", "prompt_sha256"}
_DIGEST = re.compile(r"[a-f0-9]{64}")


class MailboxError(RuntimeError):
    """The mailbox could not bind or deliver the Provider turn."""


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _unique_fields(items):
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("Duplicate mailbox field")
    return value


def _invalid_constant(_):
    raise ValueError("Nonfinite mailbox value")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Nonfinite mailbox value")
    return result


def decode_envelope(raw):
    if type(raw) is not bytes or len(raw) > MAX_ENVELOPE_BYTES:
        raise MailboxError("Invalid mailbox input size")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields,
                           parse_constant=_invalid_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        raise MailboxError("Invalid mailbox JSON") from None
    if not isinstance(value, dict):
        raise MailboxError("Expected a mailbox JSON object")
    return value


def validate_model_input(messages, *, attempt_id, prompt_sha256):
    if (not _uuid(attempt_id) or not _digest(prompt_sha256)
            or not isinstance(messages, (list, tuple)) or not messages):
        raise MailboxError("Invalid initial model context")
    expected_id = str(uuid5(UUID(attempt_id), MODEL))
    remaining = MAX_ENVELOPE_BYTES
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or set(message) != {"role", "id", "content"}:
            raise MailboxError("Invalid initial model message")
        final = index == len(messages) - 1
        role = "user" if final else "system"
        if message["role"] != role:
            raise MailboxError("Model history is not permitted")
        message_id, content = message["id"], message["content"]
        if (not isinstance(content, str) or len(content) > remaining
                or (message_id is not None and (not isinstance(message_id, str) or len(message_id) > 128))):
            raise MailboxError("Invalid model message size")
        try:
            encoded = content.encode("utf-8")
            id_size = len((message_id or "").encode("utf-8"))
        except UnicodeError:
            raise MailboxError("Invalid model message text") from None
        remaining -= len(encoded) + id_size + len(role)
        if remaining < 0:
            raise MailboxError("Model messages exceed the input limit")
        if final and (message_id not in (expected_id, expected_id + "__user") or not content.strip()
                      or len(encoded) > _MAX_PROMPT_BYTES or sha256(encoded).hexdigest() != prompt_sha256):
            raise MailboxError("Model task differs from the approved initial input")


def make_request(run_id, prompt_sha256):
    if not _uuid(run_id) or not _digest(prompt_sha256):
        raise MailboxError("Invalid mailbox request binding")
    return {"run_id": run_id, "request_id": str(uuid5(UUID(run_id), "deerflow-provider-broker-turn-1")),
            "prompt_sha256": prompt_sha256}


def _validate_request(value, prompt_sha256):
    if not isinstance(value, dict) or value != make_request(value.get("run_id"), prompt_sha256):
        raise MailboxError("Invalid mailbox request binding")
    return value


def _regular(info):
    attributes = getattr(info, "st_file_attributes", 0)
    if not stat.S_ISREG(info.st_mode) or attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise MailboxError("Unsafe mailbox file")
    if info.st_size > MAX_ENVELOPE_BYTES:
        raise MailboxError("Oversized mailbox file")


def _read(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    deadline = monotonic() + 0.05
    try:
        while True:
            before = path.lstat()
            _regular(before)
            if before.st_nlink == 1:
                with os.fdopen(os.open(path, flags), "rb") as source:
                    after = os.fstat(source.fileno())
                    _regular(after)
                    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                        raise MailboxError("Mailbox identity changed")
                    if after.st_nlink == 1:
                        return decode_envelope(source.read(MAX_ENVELOPE_BYTES + 1))
            # The staged and final names briefly share an inode during publication.
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise MailboxError("Linked mailbox file")
            sleep(min(0.005, remaining))
    except FileNotFoundError:
        return None
    except OSError:
        raise MailboxError("Mailbox file unavailable") from None


def _publish(path, value):
    staged = None
    try:
        prior = _read(path)
        if prior is None:
            raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
            if len(raw) > MAX_ENVELOPE_BYTES:
                raise MailboxError("Oversized mailbox publication")
            with NamedTemporaryFile(dir=path.parent, prefix=".provider-", delete=False) as output:
                staged = Path(output.name)
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(staged, path)
                return
            except FileExistsError:
                prior = _read(path)
        if prior != value:
            raise MailboxError("Mailbox publication conflicts with an existing entry")
    except OSError:
        raise MailboxError("Mailbox publication failed") from None
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                raise MailboxError("Mailbox publication failed") from None


def publish_request(work, request, *, prompt_sha256):
    _publish(Path(work) / _REQUEST, _validate_request(request, prompt_sha256))


def pull_request(work, *, prompt_sha256):
    if not _digest(prompt_sha256):
        raise MailboxError("Invalid mailbox prompt digest")
    value = _read(Path(work) / _REQUEST)
    return None if value is None else _validate_request(value, prompt_sha256)


def make_response(request, body):
    if not isinstance(request, dict):
        raise MailboxError("Invalid mailbox request binding")
    _validate_request(request, request.get("prompt_sha256"))
    if body is None:
        return {**request, "status": "FAILED"}
    if type(body) is not bytes or not 0 < len(body) <= MAX_RESPONSE_BYTES:
        raise MailboxError("Invalid mailbox response size")
    return {**request, "status": "OK", "body_sha256": sha256(body).hexdigest(),
            "body_base64": b64encode(body).decode("ascii")}


def _response_body(value, request, *, fields=_BINDING):
    if not isinstance(value, dict) or {key: value.get(key) for key in fields} != request:
        raise MailboxError("Mailbox response does not match the request")
    if value == {**request, "status": "FAILED"}:
        return None
    encoded, digest = value.get("body_base64"), value.get("body_sha256")
    if (set(value) != {*fields, "status", "body_sha256", "body_base64"} or value["status"] != "OK"
            or not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_RESPONSE_BYTES + 2) // 3)
            or not _digest(digest)):
        raise MailboxError("Invalid mailbox response envelope")
    try:
        body = b64decode(encoded, validate=True)
    except ValueError:
        raise MailboxError("Invalid mailbox response encoding") from None
    if (not 0 < len(body) <= MAX_RESPONSE_BYTES or sha256(body).hexdigest() != digest
            or b64encode(body).decode("ascii") != encoded):
        raise MailboxError("Invalid mailbox response integrity")
    return body


def push_response(work, response, *, prompt_sha256):
    request = pull_request(work, prompt_sha256=prompt_sha256)
    if request is None:
        raise MailboxError("No mailbox request is published")
    _response_body(response, request)
    _publish(Path(work) / _RESPONSE, response)


def read_response(work, request, *, prompt_sha256):
    if pull_request(work, prompt_sha256=prompt_sha256) != _validate_request(request, prompt_sha256):
        raise MailboxError("Unexpected mailbox request")
    value = _read(Path(work) / _RESPONSE)
    if value is None:
        return None
    body = _response_body(value, request)
    if body is None:
        raise MailboxError("Provider response unavailable")
    return body


_REPORT_BINDING = _BINDING | {"slot", "purpose", "previous_delivery_sha256"}
_REPORT_SLOTS = 6


def make_report_request(run_id, prompt_sha256, *, slot, purpose, previous_delivery_sha256=None):
    if (not _uuid(run_id) or not _digest(prompt_sha256) or type(slot) is not int
            or not 1 <= slot <= _REPORT_SLOTS or purpose not in ("lead", "summary")
            or (slot == 1 and (purpose != "lead" or previous_delivery_sha256 is not None))
            or (slot > 1 and not _digest(previous_delivery_sha256))):
        raise MailboxError("Invalid report mailbox binding")
    request_id = str(uuid5(UUID(run_id), f"deerflow-report-broker/{slot}/{purpose}"))
    return {"run_id": run_id, "request_id": request_id, "prompt_sha256": prompt_sha256,
            "slot": slot, "purpose": purpose, "previous_delivery_sha256": previous_delivery_sha256}


def _report_request(value, run_id, prompt_sha256):
    if not isinstance(value, dict) or value != make_report_request(
            run_id, prompt_sha256, slot=value.get("slot"), purpose=value.get("purpose"),
            previous_delivery_sha256=value.get("previous_delivery_sha256")):
        raise MailboxError("Report mailbox request has a different binding")
    return value


def _report_files(work, slot):
    root = Path(work)
    return root / f"report-request-{slot}.json", root / f"report-response-{slot}.json"


_REPORT_RESUME = "report-resume-prefix.json"


def _report_resume(value):
    fields = {"parent_run_id", "prompt_sha256", "slots", "previous_delivery_sha256", "summary", "source_seal_sha256"}
    if (type(value) is not dict or set(value) != fields or not _uuid(value["parent_run_id"])
            or any(not _digest(value[key]) for key in ("prompt_sha256", "previous_delivery_sha256", "source_seal_sha256"))
            or type(value["slots"]) is not int or not 1 <= value["slots"] < _REPORT_SLOTS
            or type(value["summary"]) is not bool or (value["summary"] and value["slots"] < 2)):
        raise MailboxError("Invalid sealed report prefix")
    return value


def install_report_prefix(work, proof):
    """Install an already-authorized prefix in a clean replacement mailbox."""
    path = Path(work) / _REPORT_RESUME
    proof = _report_resume(proof)
    if _read(path) is None:
        for slot in range(1, _REPORT_SLOTS + 1):
            if any(_read(item) is not None for item in (
                    *_report_files(work, slot), Path(work) / f"report-invocation-{slot}.json")):
                raise MailboxError("Report replacement requires an untouched mailbox")
    _publish(path, proof)


def _report_start(work, run_id, prompt_sha256):
    record = _read(Path(work) / _REPORT_RESUME)
    if record is None:
        return 1, None, False
    prior = _report_resume(record)
    if prior["parent_run_id"] == run_id or prior["prompt_sha256"] != prompt_sha256:
        raise MailboxError("Report mailbox rejects its retired Run or changed prompt")
    return prior["slots"] + 1, prior["previous_delivery_sha256"], prior["summary"]


def _report_prefix(work, run_id, prompt_sha256, through):
    """Validate the available prefix, stopping at the first incomplete slot."""
    first, previous, summary = _report_start(work, run_id, prompt_sha256)
    for slot in range(first, through + 1):
        req_path, response_path = _report_files(work, slot)
        request = _read(req_path)
        if request is None:
            if _read(response_path) is not None:
                raise MailboxError("Report response has no published request")
            return slot, previous, summary, None
        _report_request(request, run_id, prompt_sha256)
        if (request["slot"] != slot or request["previous_delivery_sha256"] != previous
                or (summary and request["purpose"] == "summary")):
            raise MailboxError("Report mailbox differs from its established sequence")
        response = _read(response_path)
        if response is None:
            return slot, previous, summary, request
        body = _response_body(response, request, fields=_REPORT_BINDING)
        if body is None:
            raise MailboxError("Report Provider response unavailable")
        previous = sha256(body).hexdigest()
        summary = summary or request["purpose"] == "summary"
    return max(first, through + 1), previous, summary, None


def publish_report_request(work, request, *, run_id, prompt_sha256):
    request = _report_request(request, run_id, prompt_sha256)
    slot = request["slot"]
    index, previous, summary, _ = _report_prefix(work, run_id, prompt_sha256, slot - 1)
    if (index != slot or previous != request["previous_delivery_sha256"]
            or (summary and request["purpose"] == "summary")):
        raise MailboxError("Report mailbox request lacks its previous delivery")
    path, _ = _report_files(work, slot)
    _publish(path, request)


def pull_report_request(work, *, run_id, prompt_sha256):
    if not _uuid(run_id) or not _digest(prompt_sha256):
        raise MailboxError("Invalid report mailbox identity")
    _, _, _, request = _report_prefix(work, run_id, prompt_sha256, _REPORT_SLOTS)
    return request


def make_report_response(request, body):
    if not isinstance(request, dict):
        raise MailboxError("Invalid report mailbox response binding")
    _report_request(request, request.get("run_id"), request.get("prompt_sha256"))
    if type(body) is not bytes or not 0 < len(body) <= MAX_RESPONSE_BYTES:
        raise MailboxError("Invalid report mailbox response size")
    return {**request, "status": "OK", "body_sha256": sha256(body).hexdigest(),
            "body_base64": b64encode(body).decode("ascii")}


def push_report_response(work, response, *, run_id, prompt_sha256):
    if not isinstance(response, dict):
        raise MailboxError("Invalid report mailbox response")
    request = _report_request({field: response.get(field) for field in _REPORT_BINDING}, run_id, prompt_sha256)
    slot = request["slot"]
    index, previous, summary, _ = _report_prefix(work, run_id, prompt_sha256, slot - 1)
    request_path, path = _report_files(work, slot)
    if (index != slot or previous != request["previous_delivery_sha256"] or _read(request_path) != request
            or (summary and request["purpose"] == "summary")):
        raise MailboxError("No matching report mailbox request is published")
    if _response_body(response, request, fields=_REPORT_BINDING) is None:
        raise MailboxError("Report mailbox response lacks a Provider projection")
    _publish(path, response)


def read_report_response(work, request, *, run_id, prompt_sha256):
    request = _report_request(request, run_id, prompt_sha256)
    slot = request["slot"]
    index, previous, summary, _ = _report_prefix(work, run_id, prompt_sha256, slot - 1)
    request_path, path = _report_files(work, slot)
    if (index != slot or previous != request["previous_delivery_sha256"] or _read(request_path) != request
            or (summary and request["purpose"] == "summary")):
        raise MailboxError("Unexpected report mailbox request")
    response = _read(path)
    if response is None:
        return None
    body = _response_body(response, request, fields=_REPORT_BINDING)
    if body is None:
        raise MailboxError("Report Provider response unavailable")
    return body


def bind_report_invocation(work, *, run_id, prompt_sha256, invocation_sha256, purpose):
    """Persist one native call before publication and replay it across same-Run retries."""
    if not all((_uuid(run_id), _digest(prompt_sha256), _digest(invocation_sha256))) or purpose not in ("lead", "summary"):
        raise MailboxError("Invalid native report invocation")
    first, _, _ = _report_start(work, run_id, prompt_sha256)
    for slot in range(first, _REPORT_SLOTS + 1):
        path = Path(work) / f"report-invocation-{slot}.json"
        record = _read(path)
        index, previous, summary, _ = _report_prefix(work, run_id, prompt_sha256, slot - 1)
        request_path, response_path = _report_files(work, slot)
        if index != slot:
            raise MailboxError("Prior report invocation is not delivered")
        if record is None:
            if _read(request_path) is not None or _read(response_path) is not None:
                raise MailboxError("Report slot lacks its original native invocation")
            if summary and purpose == "summary":
                raise MailboxError("Native report summary already delivered")
            request = make_report_request(run_id, prompt_sha256, slot=slot, purpose=purpose,
                                          previous_delivery_sha256=previous)
            _publish(path, {"invocation_sha256": invocation_sha256, "request": request})
        else:
            if set(record) != {"invocation_sha256", "request"} or not _digest(record["invocation_sha256"]):
                raise MailboxError("Invalid persisted native report invocation")
            request = _report_request(record["request"], run_id, prompt_sha256)
            if request["slot"] != slot or request["previous_delivery_sha256"] != previous:
                raise MailboxError("Native report invocation differs from its original sequence")
            if record["invocation_sha256"] != invocation_sha256:
                continue
            if request["purpose"] != purpose:
                raise MailboxError("Native report invocation cannot change purpose")
        publish_report_request(work, request, run_id=run_id, prompt_sha256=prompt_sha256)
        return request
    raise MailboxError("No report slots remain")

def _tool_observation_path(work, run, call_id):
    if not _uuid(run) or not isinstance(call_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,96}", call_id) is None:
        raise MailboxError("Invalid report tool observation identity")
    # Only a digest becomes part of the filename; never use the received ID as a path.
    token = sha256(json.dumps([run, call_id], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return Path(work) / ("report-tool-" + token + ".json")


def _validate_report_tool_receipt(value, attempt, run, call_id):
    fields = {"attempt_id", "run_id", "request_id", "response_sha256", "call_id", "name", "result"}
    if (type(value) is not dict or set(value) != fields
            or value["attempt_id"] != attempt or value["run_id"] != run or value["call_id"] != call_id
            or not _uuid(value["request_id"]) or not _digest(value["response_sha256"])
            or value["name"] not in ("write_approved_file", "present_files") or type(value["result"]) is not dict):
        raise MailboxError("Unmatched native report tool receipt")
    return value


def read_report_tool_receipt(work, attempt, run, call_id):
    original = _read(_tool_observation_path(work, run, call_id))
    return None if original is None else _validate_report_tool_receipt(original, attempt, run, call_id)
