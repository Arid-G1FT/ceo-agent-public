"""Restrict the pinned gateway's HTTP dispatch to one approved Attempt, prompt, model and idempotency key."""
import hashlib
import json
import re
from uuid import UUID, uuid5

from starlette.requests import Request
from starlette.responses import JSONResponse
from packages.contracts.deerflow import output_files
from packages.contracts.secrets import contains_secret


UUID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def _unique_json_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON fields")
    return fields


def _reject_json_constant(_):
    raise ValueError("invalid JSON constant")


def single_attempt_app(upstream, attempt_id, model, prompt_sha256, approved_files=(), *,
                       writer_binding=None, resource_observer=None, continuation_authorizer=None,
                       allow_initial_dispatch=True):
    """An optional async authorizer evaluates the bound continuation on every dispatch or replay."""
    if str(UUID(attempt_id)) != attempt_id or not model or not re.fullmatch("[a-f0-9]{64}", prompt_sha256):
        raise ValueError("invalid dedicated gateway configuration")
    if continuation_authorizer is not None and not callable(continuation_authorizer):
        raise ValueError("invalid continuation authorizer")
    if type(allow_initial_dispatch) is not bool:
        raise ValueError("invalid initial dispatch setting")
    thread = "/api/threads/" + attempt_id
    runs = thread + "/runs"
    downloads = {thread + "/artifacts/mnt/user-data/outputs/" + name for name in output_files(approved_files)}
    run_path = re.compile(re.escape(runs) + "/" + UUID_PATTERN)
    marker = {"ceo_agent_attempt_id": attempt_id}
    message_id = str(uuid5(UUID(attempt_id), model))

    def permitted_dispatch(request, body):
        if request.url.path == "/api/threads":
            return body == {"thread_id": attempt_id, "metadata": marker}
        if request.headers.get("Idempotency-Key") != attempt_id or not isinstance(body, dict):
            return False
        messages = body.get("input", {}).get("messages") if isinstance(body.get("input"), dict) else None
        if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict):
            return False
        item = messages[0]
        return (set(item) == {"id", "role", "content"} and item["role"] == "user" and item["id"] == message_id
                and isinstance(item["content"], str) and hashlib.sha256(item["content"].encode()).hexdigest() == prompt_sha256
                and body == {"input": {"messages": messages}, "metadata": marker,
                             "config": {"configurable": {"model_name": model}}})

    async def permitted_continuation(request, body):
        if not isinstance(body, dict) or set(body) != {"command", "checkpoint_id", "metadata", "config"}:
            return False
        metadata = body["metadata"]
        if not isinstance(metadata, dict):
            return False
        key = metadata.get("ceo_continuation_key")
        parent_run = metadata.get("ceo_parent_run_id")
        checkpoint = body["checkpoint_id"]
        if not all(isinstance(value, str) and re.fullmatch(UUID_PATTERN, value) for value in (key, parent_run, checkpoint)):
            return False
        if (key == attempt_id or request.headers.getlist("Idempotency-Key") != [key]
                or metadata != {**marker, "ceo_parent_run_id": parent_run, "ceo_checkpoint_id": checkpoint,
                                "ceo_continuation_key": key}
                or body["config"] != {"configurable": {"model_name": model}}):
            return False
        command = body["command"]
        if not isinstance(command, dict) or set(command) != {"resume"}:
            return False
        replies = command["resume"]
        if not isinstance(replies, dict) or len(replies) != 1:
            return False
        interrupt, reply = next(iter(replies.items()))
        if (not re.fullmatch(r"[a-f0-9]{32}", interrupt) or not isinstance(reply, str)
                or not reply.strip() or len(reply) > 2048 or contains_secret(reply)):
            return False
        candidate = {"attempt_id": attempt_id, "parent_run_id": parent_run, "checkpoint_id": checkpoint,
                     "interrupt_id": interrupt, "reply_sha256": hashlib.sha256(reply.encode("utf-8")).hexdigest(),
                     "model_name": model, "key": key}
        try:
            return await continuation_authorizer(candidate) is True
        except Exception:
            return False

    async def guarded(scope, receive, send):
        if scope["type"] == "lifespan":
            return await upstream(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        request = Request(scope, receive)
        path, method = request.url.path, request.method
        if resource_observer and method == "GET" and path == "/api/ceo-agent/resource-state" and not request.url.query:
            return await JSONResponse(resource_observer.read())(scope, receive, send)
        if writer_binding and method == "GET" and path == "/api/ceo-agent/output-binding" and not request.url.query:
            return await JSONResponse(writer_binding)(scope, receive, send)
        if (continuation_authorizer is not None and method == "GET" and path == thread + "/state"
                and not request.url.query):
            return await upstream(scope, receive, send)
        base, _, suffix = path.rpartition("/")
        if method == "GET" and downloads:
            if (path in downloads and request.url.query == "download=true") or (
                    run_path.fullmatch(base) and suffix == "workspace-changes" and request.url.query == "include_diff=false"):
                return await upstream(scope, receive, send)
        if method == "GET" and (path in ("/health", "/health/ready", thread) or run_path.fullmatch(path)
                or (run_path.fullmatch(base) and suffix in ("events", "messages"))):
            return await upstream(scope, receive, send)
        if method == "POST" and run_path.fullmatch(base) and suffix == "cancel" and request.url.query == "wait=true":
            return await upstream(scope, receive, send)
        if method == "POST" and path in ("/api/threads", runs):
            payload = bytearray()
            async for block in request.stream():
                payload.extend(block)
                if len(payload) > 256 * 1024:
                    break
            else:
                try:
                    body = json.loads(payload, object_pairs_hook=_unique_json_fields, parse_constant=_reject_json_constant)
                    allowed = (allow_initial_dispatch and permitted_dispatch(request, body)) or (
                        continuation_authorizer is not None and path == runs and not request.url.query
                        and await permitted_continuation(request, body)
                    )
                except (ValueError, RecursionError):
                    allowed = False
                if allowed:
                    pending = True
                    async def replay():
                        nonlocal pending
                        if pending:
                            pending = False
                            return {"type": "http.request", "body": bytes(payload), "more_body": False}
                        return await receive()
                    return await upstream(scope, replay, send)
        await JSONResponse({"detail": "outside dedicated Run scope"}, status_code=403)(scope, receive, send)
    return guarded
