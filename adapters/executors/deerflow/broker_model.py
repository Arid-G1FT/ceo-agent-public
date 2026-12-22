"""The official Gateway's single-turn text model backed by the host Broker."""

import asyncio
import re
from time import monotonic
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.runtime import get_runtime
from pydantic import ConfigDict

from adapters.executors.deerflow.container_broker import (
    MAX_ENVELOPE_BYTES, MODEL, MailboxError, decode_envelope, make_request, publish_request, read_response, validate_model_input,
)
from packages.contracts.secrets import contains_secret


_WAIT_SECONDS = 35
_RESPONSE_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")


def _completion(raw):
    body = decode_envelope(raw)
    response_id, created = body.get("id"), body.get("created")
    choices, usage = body.get("choices"), body.get("usage")
    if (set(body) != {"id", "object", "created", "model", "usage", "choices"}
            or body["object"] != "chat.completion" or body["model"] != MODEL
            or not isinstance(response_id, str) or not _RESPONSE_ID.fullmatch(response_id)
            or type(created) is not int or not 0 <= created <= 2**63 - 1
            or not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
            or not isinstance(usage, dict) or set(usage) != {"prompt_tokens", "completion_tokens", "total_tokens"}
            or contains_secret(body)):
        raise MailboxError("Invalid Broker completion")
    choice = choices[0]
    message, finish_reason = choice.get("message"), choice.get("finish_reason")
    if (set(choice) != {"index", "finish_reason", "message"} or type(choice["index"]) is not int
            or choice["index"] != 0 or finish_reason not in ("stop", "length") or not isinstance(message, dict)
            or set(message) != {"role", "content"} or message["role"] != "assistant"
            or not isinstance(message["content"], str) or not message["content"].strip()):
        raise MailboxError("Invalid Broker assistant message")
    input_tokens, output_tokens, total_tokens = (usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if (not all(type(count) is int for count in (input_tokens, output_tokens, total_tokens))
            or input_tokens <= 0 or output_tokens < 0 or input_tokens + output_tokens != total_tokens):
        raise MailboxError("Invalid Broker completion usage")
    message["content"].encode("utf-8")
    metadata = {"model_name": MODEL, "finish_reason": finish_reason, "provider_response_id": response_id}
    answer = AIMessage(content=message["content"], response_metadata=metadata,
                       usage_metadata={"input_tokens": input_tokens, "output_tokens": output_tokens,
                                       "total_tokens": total_tokens})
    return ChatResult(generations=[ChatGeneration(message=answer, generation_info={"finish_reason": finish_reason})])


class BrokerChatModel(BaseChatModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal["deepseek-v4-pro"]
    cache: Literal[False] = False
    disable_streaming: Literal[True] = True
    output_version: Literal["v0"] = "v0"

    @property
    def _llm_type(self):
        return "deerflow-host-text-broker"

    def bind_tools(self, tools, **kwargs):
        if tools or kwargs:
            raise MailboxError("Broker model does not accept tools")
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise MailboxError("Broker model requires the async Gateway")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        try:
            from scripts.deerflow_container_entry import WORK, _read_bootstrap, _stop_requested

            if stop is not None or kwargs:
                raise MailboxError("Broker model does not accept generation overrides")
            bootstrap = _read_bootstrap(WORK)
            context = get_runtime().context
            if (bootstrap.get("mode") != "text-broker" or bootstrap.get("files") != {}
                    or not isinstance(context, dict) or context.get("thread_id") != bootstrap["attempt_id"]):
                raise MailboxError("Broker model Run is outside the owned Attempt")
            projected = []
            remaining = MAX_ENVELOPE_BYTES
            for message in messages:
                if (not isinstance(message, (HumanMessage, SystemMessage))
                        or {"tool_calls", "function_call"}.intersection(message.additional_kwargs)):
                    raise MailboxError("Broker model rejects history and tools")
                content = message.content
                role = "user" if isinstance(message, HumanMessage) else "system"
                if not isinstance(content, str) or len(content) > remaining:
                    raise MailboxError("Broker model messages exceed the input limit")
                remaining -= len(content.encode("utf-8")) + len((message.id or "").encode("utf-8")) + len(role)
                if remaining < 0:
                    raise MailboxError("Broker model messages exceed the input limit")
                if isinstance(message, HumanMessage) and "original_user_content" in message.additional_kwargs:
                    from deerflow.agents.middlewares.input_sanitization_middleware import frame_untrusted_text

                    original = message.additional_kwargs["original_user_content"]
                    if (type(original) is not str or len(original) > 8192 or len(original.encode("utf-8")) > 8192
                            or not isinstance(content, str) or len(content) > MAX_ENVELOPE_BYTES
                            or content != frame_untrusted_text(original)):
                        raise MailboxError("Broker model input framing differs from the fixed middleware")
                    content = original
                projected.append({"role": role, "id": message.id, "content": content})
            prompt_hash = bootstrap["prompt_sha256"]
            validate_model_input(projected, attempt_id=bootstrap["attempt_id"], prompt_sha256=prompt_hash)
            request = make_request(context.get("run_id"), prompt_hash)
            if _stop_requested(WORK):
                raise MailboxError("Broker model stopped")
            publish_request(WORK, request, prompt_sha256=prompt_hash)
            deadline = monotonic() + _WAIT_SECONDS
            while monotonic() < deadline and not _stop_requested(WORK):
                response = read_response(WORK, request, prompt_sha256=prompt_hash)
                if response is not None and monotonic() < deadline and not _stop_requested(WORK):
                    return _completion(response)
                await asyncio.sleep(min(0.05, max(0, deadline - monotonic())))
            raise MailboxError("Broker model response deadline elapsed")
        except Exception:
            raise MailboxError("Broker model invocation failed") from None
