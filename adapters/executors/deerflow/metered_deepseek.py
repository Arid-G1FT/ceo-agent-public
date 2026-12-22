"""Bound and account for every DeepSeek HTTP request in the isolated DeerFlow gateway."""
from contextlib import contextmanager
import json
import os
import re
from uuid import UUID

import httpx
from deerflow.models.patched_deepseek import PatchedChatDeepSeek
from pydantic import model_validator

from adapters.executors.kimi_code import provider
from packages.contracts.secrets import contains_secret


MODEL = "deepseek-v4-pro"
BASE = "https://api.deepseek.com"
MODEL_NAME = re.compile(r"(?:[A-Za-z][A-Za-z0-9-]{0,22}/)?[A-Za-z][A-Za-z0-9]{0,20}(?:[._-][A-Za-z0-9]{1,24}){0,6}")
COMPLETION_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|chatcmpl-[A-Za-z0-9_-]{1,80}")


def _safe_identifier(value, pattern):
    if isinstance(value, str) and len(value) <= 96 and pattern.fullmatch(value) and not contains_secret(value):
        return value
    return None


@contextmanager
def _account(request):
    if request.method != "POST" or str(request.url) != BASE + "/chat/completions":
        raise ValueError("only the official DeepSeek chat endpoint is enabled")
    if os.environ.get("CEO_DEERFLOW_DEEPSEEK_LIVE") != "1":
        raise ValueError("DeepSeek run authorization missing")
    attempt = os.environ.get("CEO_DEERFLOW_ATTEMPT_ID", "")
    if str(UUID(attempt)) != attempt:
        raise ValueError("expected canonical Attempt UUID")
    body = json.loads(request.content)
    if body.get("model") != MODEL or body.get("stream") or body.get("n", 1) != 1:
        raise ValueError("expected one non-streamed DeepSeek completion")
    cap = body.get("max_tokens", body.get("max_completion_tokens"))
    if type(cap) is not int or cap <= 0 or ("max_tokens" in body and "max_completion_tokens" in body):
        raise ValueError("expected one bounded output limit")
    messages = body["messages"]
    for message in messages:
        content = message.get("content")
        if content is not None and not isinstance(content, str) and not (
            isinstance(content, list) and all(isinstance(part, dict) and part.get("type") == "text" for part in content)
        ):
            raise ValueError("only text messages are supported by this budget")
    # Byte-fallback bound for text plus room for the provider's chat/tool framing.
    bound = len(request.content) + 1024 + 64 * (len(messages) + len(body.get("tools", []))) + cap
    receipt, reserved = provider.reserve(attempt, "DeerFlow DeepSeek Run", required_tokens=bound,
                                        require_project_books=True)
    accounting = {"tokens": None, "status": "FAILED", "usage_status": "UNAVAILABLE"}
    try:
        yield accounting
    finally:
        provider.settle(receipt, reserved, **accounting, process_started=True, provider="deepseek",
                        model=MODEL, cash_reconciliation_status="PROVIDER_STATEMENT_UNVERIFIED")


def _record_usage(response, accounting):
    accounting["http_status"] = response.status_code
    if not response.is_success:
        return
    body = response.json()
    accounting.update(response_model=_safe_identifier(body.get("model"), MODEL_NAME),
                      provider_response_id=_safe_identifier(body.get("id"), COMPLETION_ID))
    usage = body.get("usage") or {}
    prompt, completion, total = (usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if (not all(type(n) is int and n >= 0 for n in (prompt, completion, total))
            or prompt == 0 or total != prompt + completion):
        raise ValueError("DeepSeek returned incomplete usage")
    accounting.update(tokens=total, input_tokens=prompt, output_tokens=completion, status="SUCCEEDED",
                      usage_status="AUDITED")


class _MeteredTransport(httpx.HTTPTransport):
    def handle_request(self, request):
        with _account(request) as accounting:
            response = super().handle_request(request)
            try:
                response.read()
                _record_usage(response, accounting)
            finally:
                response.close()
            return response


class _MeteredAsyncTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        with _account(request) as accounting:
            response = await super().handle_async_request(request)
            try:
                await response.aread()
                _record_usage(response, accounting)
            finally:
                await response.aclose()
            return response


class MeteredChatDeepSeek(PatchedChatDeepSeek):
    """The gateway receives whole messages. Only complete provider usage can settle a call."""

    @model_validator(mode="after")
    def validate_environment(self):
        if self.api_base.rstrip("/") != BASE or self.model_name != MODEL or not self.api_key:
            raise ValueError("expected the official DeepSeek project model and its API configuration")
        if any(v is not None for v in (self.client, self.async_client, self.root_client, self.root_async_client,
                                       self.http_client, self.http_async_client)):
            raise ValueError("the isolated gateway owns the DeepSeek transports")
        self.max_retries = 0
        self.streaming = False
        self.disable_streaming = True
        self.http_client = httpx.Client(transport=_MeteredTransport(retries=0), trust_env=False,
                                        follow_redirects=False)
        self.http_async_client = httpx.AsyncClient(transport=_MeteredAsyncTransport(retries=0), trust_env=False,
                                                   follow_redirects=False)
        return super().validate_environment()
