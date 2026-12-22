"""Sanitized status and process-local account comparison for the isolated Codex profile."""
from enum import StrEnum
import hmac
import json
import re
from secrets import token_bytes

from fastapi import HTTPException


HOST_LOGIN_UNSUPPORTED = "HOST_LOGIN_UNSUPPORTED"
UNSENT_REASONS = {"ACCOUNT_CHANGED", "ACCOUNT_UNVERIFIABLE", "SIGN_IN_REQUIRED", "OTHER_AUTH",
                  "AUTH_REJECTED", "CONNECTION_UNAVAILABLE"}


class AccountStatus(StrEnum):
    CACHED_CHATGPT = "CACHED_CHATGPT"
    NOT_SIGNED_IN = "NOT_SIGNED_IN"
    OTHER_AUTH = "OTHER_AUTH"
    UNAVAILABLE = "UNAVAILABLE"


def classify_login_status(code, output):
    lines = [line for line in output.splitlines() if line and not line.startswith(
        b"WARNING: failed to clean up stale arg0 temp dirs:")]
    if code == 0 and lines == [b"Logged in using ChatGPT"]:
        return AccountStatus.CACHED_CHATGPT
    if code == 1 and lines == [b"Not logged in"]:
        return AccountStatus.NOT_SIGNED_IN
    if code == 0 and lines and lines[0].startswith((
            b"API key configured", b"Logged in using an API key", b"Logged in using access token",
            b"Logged in using personal access token", b"Logged in using Amazon Bedrock",
            b"Logged in using workload identity")):
        return AccountStatus.OTHER_AUTH
    return AccountStatus.UNAVAILABLE


class AccountCheckFailure(HTTPException):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(503 if reason == "CONNECTION_UNAVAILABLE" else 403, reason)


def _valid_identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,253}", value) is not None


class AccountBinding:
    """Only an equality guard for one controller, with no durable account identifier."""

    def __init__(self):
        self._owner = self._workspace = None
        self._key = token_bytes(32)
        self._sealed = False

    def seal(self):
        self._sealed = True

    def confirm(self, result):
        if not isinstance(result, dict) or result.get("requiresOpenaiAuth") is not True or "account" not in result:
            raise AccountCheckFailure("ACCOUNT_UNVERIFIABLE")
        account = result["account"]
        if account is None:
            raise AccountCheckFailure("SIGN_IN_REQUIRED")
        if not isinstance(account, dict) or not isinstance(account.get("type"), str):
            raise AccountCheckFailure("ACCOUNT_UNVERIFIABLE")
        if account["type"] != "chatgpt":
            raise AccountCheckFailure("OTHER_AUTH")
        owner = result.get("userId")
        kind = "userId"
        if owner is None:
            kind = "email"
            owner = account.get("email")
            if (not isinstance(owner, str) or len(owner) > 254 or not owner.isprintable()
                    or not re.fullmatch(r"[^@\s]+@[^@\s]+", owner)):
                raise AccountCheckFailure("ACCOUNT_UNVERIFIABLE")
        elif not _valid_identifier(owner):
            raise AccountCheckFailure("ACCOUNT_UNVERIFIABLE")
        workspace = None
        routing = result.get("workspaceRouting")
        if routing is not None:
            workspace = routing.get("chatgptAccountId") if isinstance(routing, dict) else None
            if not _valid_identifier(workspace):
                raise AccountCheckFailure("ACCOUNT_UNVERIFIABLE")
        identity = hmac.digest(self._key, json.dumps([kind, owner]).encode(), "sha256")
        route = hmac.digest(self._key, json.dumps(["workspace", workspace]).encode(), "sha256") if workspace else None
        if self._owner is not None and not hmac.compare_digest(self._owner, identity):
            raise AccountCheckFailure("ACCOUNT_CHANGED")
        if ((self._workspace is not None or self._sealed)
                and not hmac.compare_digest(self._workspace or b"", route or b"")):
            raise AccountCheckFailure("ACCOUNT_CHANGED")
        self._owner, self._workspace = identity, route


def turn_failure_reason(error):
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    if info == "unauthorized":
        return "AUTH_REJECTED"
    if isinstance(info, dict):
        for method in ("httpConnectionFailed", "responseStreamConnectionFailed", "responseStreamDisconnected",
                       "responseTooManyFailedAttempts"):
            connection = info.get(method)
            if isinstance(connection, dict):
                status = connection.get("httpStatusCode")
                if status == 401:
                    return "AUTH_REJECTED"
                if status is None or (type(status) is int and 500 <= status < 600):
                    return "UPSTREAM_UNAVAILABLE"
    return "TURN_FAILED"
