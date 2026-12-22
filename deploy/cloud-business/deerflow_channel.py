"""Bounded RPC over an already authenticated operator pipe; never a network listener."""
import asyncio
from base64 import b64decode, b64encode
import json

from fastapi import FastAPI

from deerflow_operator import MAX_BODY_BYTES, OperatorRequestDenied, OperatorRequestGate
from packages.contracts.deerflow_channel import MAX_FRAME, decode_frame, decode_line, encode_line, handshake, validate_request
from services.control_plane.main import create_app


MAX_RESPONSE = 2 * 1024 * 1024


async def serve_stdio(channel, reader, writer, *, nonce, release_sha256, scope_sha256):
    """The trusted launcher supplies the scope; stdin supplies only ordered RPC."""
    async def write(frame):
        writer.write(encode_line(frame))
        await asyncio.wait_for(writer.drain(), timeout=min(30, channel.gate.remaining_seconds()))
    try:
        await write(handshake(nonce, release_sha256, scope_sha256))
        sequence = 0
        while True:
            try:
                raw = await asyncio.wait_for(reader.readuntil(b"\n"),
                    timeout=min(30, channel.gate.remaining_seconds()))
            except asyncio.IncompleteReadError as error:
                if error.partial:
                    raise ValueError("Incomplete operator request frame") from None
                return
            except asyncio.LimitOverrunError:
                raise ValueError("Operator request exceeds its bound") from None
            frame = decode_line(raw)
            validate_request(frame, sequence + 1)
            operation = asyncio.create_task(channel.request(frame))
            peer = asyncio.create_task(reader.read(1))
            try:
                done, _ = await asyncio.wait((operation, peer), return_when=asyncio.FIRST_COMPLETED,
                    timeout=min(30, channel.gate.remaining_seconds()))
                if operation not in done:
                    raise OSError("Operator peer disconnected, sent unsolicited input, or exceeded deadline; reconcile")
                if peer in done and peer.result():
                    raise OSError("Operator peer sent unsolicited input; reconcile")
                response = operation.result()
            finally:
                # Cancellation cannot undo an already committed Kernel transaction.
                # Join both tasks and close the session; never replay an uncertain write.
                for task in (operation, peer):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(operation, peer, return_exceptions=True)
            await write(response)
            sequence += 1
    finally:
        channel.closed = True
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=2)


def review_projection(path, record):
    """Reviewers get evidence metadata, never execution fences or local storage paths."""
    if "/attempts/" in path:
        fields = {"attempt_id", "task_id", "status", "artifact_ids", "evidence_ids", "usage", "review_id",
                  "cleanup_status", "reconciliation_status", "review_note"}
    elif "/tasks/" in path:
        fields = {"task_id", "project_id", "title", "description", "status", "acceptance_criteria", "output_files"}
    elif "/artifacts/" in path:
        fields = {"artifact_id", "attempt_id", "project_id", "name", "content_type", "sha256", "created_at"}
    else:
        raise ValueError("Unexpected review metadata path")
    if not isinstance(record, dict):
        raise ValueError("Invalid review metadata")
    result = {key: value for key, value in record.items() if key in fields}
    if "/attempts/" in path and "evidence" in record:
        evidence = record["evidence"]
        if not isinstance(evidence, list) or len(evidence) != len(record.get("evidence_ids", [])):
            raise ValueError("Incomplete reviewer evidence")
        seen, projected = set(), []
        for item in evidence:
            if (not isinstance(item, dict) or item.get("attempt_id") != record["attempt_id"]
                    or item.get("task_id") != record["task_id"] or item.get("artifact_id") not in record.get("artifact_ids", [])
                    or item.get("evidence_id") not in record.get("evidence_ids", []) or item["evidence_id"] in seen
                    or type(item.get("statement")) is not str):
                raise ValueError("Foreign or ambiguous reviewer evidence")
            seen.add(item["evidence_id"])
            projected.append({key: item[key] for key in ("evidence_id", "artifact_id", "statement")})
        result["evidence"] = projected
    return result


class OperatorChannel:
    def __init__(self, scope, store):
        self.scope = scope
        self.gate = OperatorRequestGate(scope, store)
        # Reuse the actual domain routes, without the public device auth or any
        # background recovery/scheduler. The authenticated pipe and scope own admission.
        self.app = FastAPI(routes=create_app().routes, openapi_url=None, docs_url=None, redoc_url=None)
        self.sequence = 0
        self.busy = False
        self.closed = False

    async def request(self, frame):
        if self.closed or self.busy:
            raise ValueError("Invalid operator request frame")
        validate_request(frame, self.sequence + 1)
        encoded = frame["body_base64"]
        if encoded is not None and (type(encoded) is not str or len(encoded) > 1400000):
            raise ValueError("Invalid operator body")
        try:
            body = None if encoded is None else b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("Invalid operator body encoding") from None
        if encoded is not None and b64encode(body).decode("ascii") != encoded:
            raise ValueError("Noncanonical operator body encoding")
        self.sequence += 1
        try:
            payload = self.gate.authorize_request(frame["method"], frame["path"], body)
        except OperatorRequestDenied:
            return self._reply(403, b'{"detail":"operator scope denied"}')
        # Re-serialize only the exact object accepted by the gate.
        clean_body = b"" if payload is None else json.dumps(payload, allow_nan=False, ensure_ascii=False,
                                                          separators=(",", ":")).encode("utf-8")
        if len(clean_body) > MAX_BODY_BYTES:
            raise ValueError("Re-encoded operator request exceeds its bound")
        self.busy = True
        try:
            status, content_type, raw = await self._forward(frame["method"], frame["path"], clean_body)
            if frame["path"] == "/api/v1/system/status" and status == 200:
                raw = json.dumps({"execution_enabled": json.loads(raw)["execution_enabled"]}).encode()
            elif self.scope.role == "reviewer" and frame["method"] == "GET" and not frame["path"].endswith("/download") and status == 200:
                raw = json.dumps(review_projection(frame["path"], json.loads(raw)), ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")
            self.gate._check_time()
            return self._reply(status, raw, content_type)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            self.closed = True
            raise
        except Exception:
            self.closed = True  # An ambiguous write must not be retried on this channel.
            raise OSError("Operator channel failed; reconcile the owned request before retry") from None
        finally:
            self.busy = False

    def _reply(self, status, raw, content_type="application/json"):
        if type(raw) is not bytes or len(raw) > MAX_RESPONSE:
            raise ValueError("Operator response exceeds its bound")
        return {"seq": self.sequence, "status": status, "content_type": content_type,
                "body_base64": b64encode(raw).decode("ascii")}

    async def _forward(self, method, path, body):
        status, content_type, received, complete = None, "application/octet-stream", False, False
        chunks, length = [], 0

        async def receive():
            nonlocal received
            if received:
                await asyncio.Future()
            received = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            nonlocal status, content_type, complete, length
            if message["type"] == "http.response.start":
                if status is not None:
                    raise ValueError("Duplicate operator response")
                status = message["status"]
                for key, value in message.get("headers", []):
                    if key.lower() == b"content-type":
                        content_type = value.decode("ascii")
            elif message["type"] == "http.response.body":
                part = message.get("body", b"")
                length += len(part)
                if complete or length > MAX_RESPONSE:
                    raise ValueError("Operator response exceeds its bound")
                chunks.append(part)
                complete = not message.get("more_body", False)
            else:
                raise ValueError("Unsupported operator response")

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "http_version": "1.1", "method": method, "scheme": "http", "path": path,
                 "raw_path": path.encode("ascii"), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")],
                 "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 0)}
        await asyncio.wait_for(self.app(scope, receive, send), timeout=min(30, self.gate.remaining_seconds()))
        if type(status) is not int or not 100 <= status <= 599 or not complete:
            raise ValueError("Incomplete operator response")
        return status, content_type, b"".join(chunks)
