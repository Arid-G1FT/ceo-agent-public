"""Adapt the pinned DeerFlow SDK to bounded, host-verified report turns."""

from contextvars import ContextVar
import json
import re

from deerflow.agents.middlewares.summarization_middleware import DeerFlowSummarizationMiddleware
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.types import Command, interrupt

import asyncio
import os
import stat
from hashlib import sha256
from time import monotonic

from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.runtime import get_runtime

from adapters.executors.deerflow.broker_model import BrokerChatModel, _WAIT_SECONDS
from adapters.executors.deerflow.container_broker import (
    MODEL, MailboxError, _publish, _read, _report_files, _report_start, _tool_observation_path, _uuid,
    bind_report_invocation, decode_envelope, read_report_response, read_report_tool_receipt,
)

from adapters.executors.deerflow.output_writer import thread_outputs
from packages.contracts.deerflow_context import canonical
from packages.contracts.deerflow_report import (
    _CALL_ID, _PREFIX, _bad_constant, _file_receipt, _files, _tool_message, _unique, report_policy, verify_report_tools,
)
from packages.contracts.secrets import contains_secret


_ROLES = {SystemMessage: "system", HumanMessage: "user", AIMessage: "assistant", ToolMessage: "tool"}
_SOURCE_LIMIT = report_policy()["max_request_bytes"]
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,192}")
_COMPACTION = ContextVar("report_native_compaction", default=None)


def present_paths(message, files):
    """Convert one approved presentation call to the official virtual-path arguments."""
    _, _, name, arguments = _tool_message(message, _files(files))
    if name != "present_files":
        raise ValueError("Expected an approved presentation call")
    return [_PREFIX + filename for filename in arguments["filepaths"]]


def _tool_result(message, call_id, expected_names):
    if (not isinstance(message, ToolMessage) or message.tool_call_id != call_id or message.name not in expected_names
            or message.status != "success" or type(message.content) is not str):
        raise ValueError("Native report tool result differs from the approved call")
    return message.content


def observe_report_tool(message, files, native, read_file):
    """Require the current tool response and a separate bounded output reader.

    The caller must obtain the response from the bound native call and supply a
    trusted reader. The observation does not authenticate either source.
    """
    _, call_id, name, arguments = _tool_message(message, _files(files))
    if name == "present_files":
        filenames = arguments["filepaths"]
        paths = [_PREFIX + filename for filename in filenames]
        if (not isinstance(native, Command) or native.graph is not None or native.goto != () or native.resume is not None
                or not isinstance(native.update, dict) or set(native.update) != {"artifacts", "messages"}
                or native.update["artifacts"] != paths or not isinstance(native.update["messages"], list)
                or len(native.update["messages"]) != 1):
            raise ValueError("Current native presentation did not publish the approved artifacts")
        if _tool_result(native.update["messages"][0], call_id, {None, name}) != "Successfully presented files":
            raise ValueError("Current native presentation did not confirm success")
    else:
        filenames = [arguments["name"]]
        content = _tool_result(native, call_id, {name})
        if len(content) > 1024:
            raise ValueError("Native report write receipt exceeds its bound")
        receipt = json.loads(content, object_pairs_hook=_unique, parse_constant=_bad_constant)
        filename = filenames[0]
        if receipt != _file_receipt(filename, arguments["content"].encode("utf-8"), files):
            raise ValueError("Native report write receipt differs from the approved write")
    observed_files = {filename: read_file(filename, files[filename]["max_bytes"]) for filename in sorted(filenames)}
    if name == "present_files":
        receipt = {"files": [_file_receipt(filename, raw, files) for filename, raw in observed_files.items()]}
    evidence = {"call_id": call_id, "name": name, "result": receipt, "files": observed_files}
    verify_report_tools(message, files, [evidence])
    return evidence


def _call_id(value):
    return type(value) is str and _CALL_ID.fullmatch(value) is not None


def _tool_calls(calls):
    if type(calls) is not list or len(calls) > 1:
        raise ValueError("Invalid native report tool group")
    if not calls:
        return calls
    call = calls[0]
    if (type(call) is not dict or set(call) not in ({"id", "name", "args"}, {"id", "name", "args", "type"})
            or call.get("type", "tool_call") != "tool_call" or not _call_id(call["id"]) or type(call["args"]) is not dict):
        raise ValueError("Invalid native report tool call")
    args = call["args"]
    if call["name"] == "write_approved_file":
        valid = set(args) == {"name", "content"} and all(type(arg) is str and len(arg) <= _SOURCE_LIMIT for arg in args.values())
    elif call["name"] == "present_files":
        paths = args.get("filepaths")
        valid = (set(args) == {"filepaths"} and type(paths) is list and len(paths) == 2
                 and all(type(path) is str and 0 < len(path) <= 192 for path in paths) and len(set(paths)) == 2)
    else:
        valid = False
    if not valid:
        raise ValueError("Unexpected native report tool or arguments")
    return calls


def _describe(message):
    role = _ROLES.get(type(message))
    if role is None or type(message.content) is not str or len(message.content) > _SOURCE_LIMIT:
        raise ValueError("Invalid native report source message")
    value = {"id": message.id, "role": role, "content": message.content}
    if isinstance(message, AIMessage):
        if message.invalid_tool_calls:
            raise ValueError("Invalid native report tool call")
        value["tool_calls"] = _tool_calls(message.tool_calls)
    if isinstance(message, ToolMessage):
        if not _call_id(message.tool_call_id):
            raise ValueError("Missing native report tool result ID")
        value["tool_call_id"] = message.tool_call_id
    return value


def active_compaction():
    """Read a detached description of the current native compaction, if any."""
    active = _COMPACTION.get()
    return json.loads(active[0]) if active else None


class ReportSummarizationMiddleware(DeerFlowSummarizationMiddleware):
    def __init__(self, model, *, token_counter=count_tokens_approximately):
        super().__init__(model=model, trigger=("messages", 5), keep=("messages", 2), trim_tokens_to_summarize=None,
                         token_counter=token_counter)

    def compact_state(self, state, runtime, *, force=False, raise_on_failure=False):
        raise RuntimeError("Report compaction requires the asynchronous Gateway")

    async def acompact_state(self, state, runtime, *, force=False, raise_on_failure=False):
        active = []
        token = _COMPACTION.set(active)
        try:
            return await super().acompact_state(state, runtime, force=force, raise_on_failure=raise_on_failure)
        finally:
            active.clear()
            _COMPACTION.reset(token)

    def _prepare_compaction(self, state, *, force=False):
        active = _COMPACTION.get()
        original_ids = [message.id for message in state["messages"]] if active is not None else []
        prepared = super()._prepare_compaction(state, force=force)
        if active is not None and prepared is not None:
            removed, kept, previous, _ = prepared
            if (any(type(value) is not str or not _MESSAGE_ID.fullmatch(value) for value in original_ids)
                    or len(set(original_ids)) != len(original_ids)):
                raise ValueError("Native report compaction requires unique pre-existing message IDs")
            value = {"removed": [_describe(message) for message in removed],
                     "kept": [_describe(message) for message in kept], "previous_summary": previous}
            if (previous is not None and len(previous) > _SOURCE_LIMIT) or contains_secret(value):
                raise ValueError("Native report compaction source exceeds its policy")
            raw = canonical(value).encode("utf-8")
            if len(raw) > _SOURCE_LIMIT:
                raise ValueError("Native report compaction source exceeds its policy")
            active.append(raw)
        return prepared


def _report_completion(raw, files, purpose, message_id):
    body = decode_envelope(raw)
    response_id, created = body.get("id"), body.get("created")
    choices, usage = body.get("choices"), body.get("usage")
    metrics = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens", "total_tokens": "total_tokens"}
    if (set(body) != {"id", "object", "created", "model", "usage", "choices"}
            or body["object"] != "chat.completion" or body["model"] != MODEL
            or type(response_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", response_id)
            or type(created) is not int or not 0 <= created <= 2**63 - 1
            or type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict
            or type(usage) is not dict or set(usage) != set(metrics) or contains_secret(body)):
        raise MailboxError("Invalid Host report response")
    if (any(type(usage[key]) is not int for key in metrics) or usage["prompt_tokens"] <= 0
            or not 0 <= usage["completion_tokens"] <= report_policy()["parameters"]["max_tokens"]
            or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]):
        raise MailboxError("Invalid report usage")
    choice = choices[0]
    finish = choice.get("finish_reason")
    message = choice.get("message")
    if (set(choice) != {"index", "finish_reason", "message"} or type(choice.get("index")) is not int
            or choice["index"] != 0 or type(message) is not dict or message.get("role") != "assistant"):
        raise MailboxError("Invalid report choice")
    if finish == "tool_calls" and purpose == "lead":
        assistant, call_id, name, args = _tool_message(message, files)
        if assistant != message:
            raise MailboxError("Noncanonical report tool call")
        if name == "present_files":
            args = {"filepaths": present_paths(message, files)}
        calls = [{"name": name, "args": args, "id": call_id, "type": "tool_call"}]
    elif finish == "stop" and set(message) == {"role", "content"}:
        if (type(message["content"]) is not str or not message["content"].strip()
                or len(message["content"].encode("utf8")) > 16384):
            raise MailboxError("Invalid report result text")
        calls = []
    else:
        raise MailboxError("Unexpected report model result")
    metadata = {"model_name": MODEL, "finish_reason": finish, "provider_response_id": response_id}
    answer = AIMessage(id=message_id, content=message["content"], tool_calls=calls, response_metadata=metadata,
                       usage_metadata={target: usage[key] for key, target in metrics.items()})
    return ChatResult(generations=[ChatGeneration(message=answer, generation_info={"finish_reason": finish})])


class ReportBrokerChatModel(BrokerChatModel):
    """The native report model sends only an invocation reference to the Host."""
    @property
    def _llm_type(self):
        return "deerflow-host-report-broker"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        names = [convert_to_openai_tool(tool).get("function", {}).get("name") for tool in tools]
        if tool_choice is not None or kwargs or len(names) != len(set(names)) or set(names) - set(report_policy()["tools"]):
            raise MailboxError("Unapproved report model tool configuration")
        return self

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        try:
            from scripts.deerflow_container_entry import WORK, _read_bootstrap, _stop_requested

            if stop is not None or kwargs or not messages or _stop_requested(WORK):
                raise MailboxError("Report model input is unavailable")
            boot = _read_bootstrap(WORK)
            runtime = get_runtime()
            context, info = runtime.context, runtime.execution_info
            if (boot["mode"] != "report-broker" or not isinstance(context, dict)
                    or context.get("thread_id") != boot["attempt_id"] or info is None
                    or info.thread_id != boot["attempt_id"]
                    or any(type(x) is not str or not _MESSAGE_ID.fullmatch(x) for x in (info.task_id, info.checkpoint_id))):
                raise MailboxError("Report model is outside its owned native Run")
            files = _files(boot["files"])
            purpose = "summary" if active_compaction() is not None else "lead"
            identity = {"task_id": info.task_id, "checkpoint_id": info.checkpoint_id, "purpose": purpose}
            lookup = {"run_id": context.get("run_id"), "prompt_sha256": boot["prompt_sha256"]}
            key = sha256(canonical(identity).encode()).hexdigest()
            request = bind_report_invocation(WORK, **lookup, invocation_sha256=key, purpose=purpose)
            deadline = monotonic() + _WAIT_SECONDS
            while monotonic() < deadline and not _stop_requested(WORK):
                response = read_report_response(WORK, request, **lookup)
                if response is not None and monotonic() < deadline and not _stop_requested(WORK):
                    return _report_completion(response, files, purpose, request["request_id"])
                await asyncio.sleep(min(0.05, max(0, deadline - monotonic())))
            raise MailboxError("Report model response deadline elapsed")
        except Exception:
            raise MailboxError("Report model invocation failed") from None


def _read_native_output(home, attempt, name, maximum):
    root = thread_outputs(home, attempt)
    path = root / name
    if path.resolve(strict=True) != path or path.parent != root:
        raise MailboxError("Report output is outside its approved directory")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum
                or not os.path.samestat(info, path.lstat())):
            raise MailboxError("Report output bytes are not independently readable")
        raw = stream.read(maximum + 1)
    if len(raw) != info.st_size:
        raise MailboxError("Report output changed during verification")
    return raw


def _native_tool_source(request):
    from scripts.deerflow_container_entry import WORK, _read_bootstrap, _stop_requested

    binding = _read_bootstrap(WORK)
    context = request.runtime.context
    if (binding["mode"] != "report-broker" or not isinstance(context, dict)
            or context.get("thread_id") != binding["attempt_id"] or _stop_requested(WORK)):
        raise MailboxError("Report tool is outside its authorized Run")
    run = context.get("run_id")
    call = request.tool_call
    path = _tool_observation_path(WORK, run, call.get("id"))
    files = _files(binding["files"])
    lookup = {"run_id": run, "prompt_sha256": binding["prompt_sha256"]}
    if not isinstance(request.state, dict):
        raise MailboxError("Missing native report tool state")
    ai = next((msg for msg in reversed(request.state.get("messages", ())) if isinstance(msg, AIMessage)), None)
    if ai is None or not _uuid(ai.id):
        raise MailboxError("Missing delivered report AI message")
    first, _, _ = _report_start(WORK, **lookup)
    for slot in range(first, 1 + report_policy()["max_turns"]):
        mail = _read(_report_files(WORK, slot)[0])
        if mail is None:
            break
        if mail.get("request_id") != ai.id:
            continue
        if mail.get("purpose") != "lead":
            break
        raw = read_report_response(WORK, mail, **lookup)
        if raw is None:
            break
        native_ai = _report_completion(raw, files, "lead", ai.id).generations[0].message
        fields = ("id", "name", "args")
        if (len(native_ai.tool_calls) != 1 or native_ai.tool_calls != ai.tool_calls
                or {field: call.get(field) for field in fields} != {
                    field: native_ai.tool_calls[0][field] for field in fields}):
            break
        assistant = decode_envelope(raw)["choices"][0]["message"]
        scope = {"attempt_id": binding["attempt_id"], "run_id": run, "request_id": ai.id,
                 "response_sha256": sha256(raw).hexdigest()}
        return WORK, scope, path, files, assistant
    raise MailboxError("Native tool has no matching delivered Host response")


class GatewayReportMiddleware(ReportSummarizationMiddleware):
    """Opt-in native compaction for the isolated report graph."""
    def __init__(self):
        super().__init__(ReportBrokerChatModel(model=MODEL))

    async def abefore_model(self, state, runtime):
        from scripts.deerflow_container_entry import WORK, _read_bootstrap

        boot = _read_bootstrap(WORK)
        if boot.get("planned_report_checkpoint") is True:
            results = [message for message in state["messages"] if isinstance(message, ToolMessage)]
            if len(results) == 1:
                tool, = results
                run = runtime.context["run_id"]
                start, _, _ = _report_start(WORK, run, boot["prompt_sha256"])
                if (tool.name != "write_approved_file" or tool.status != "success"
                        or (start == 1 and read_report_tool_receipt(
                            WORK, boot["attempt_id"], run, tool.tool_call_id) is None)
                        or start > 2):
                    raise MailboxError("Planned report boundary does not follow a verified first write")
                if interrupt({"kind": "ceo_input", "marker": "report-cutover"}) != "continue":
                    raise MailboxError("The report checkpoint requires its exact authorized continuation")
        return await super().abefore_model(state, runtime)

    async def acompact_state(self, state, runtime, *, force=False, raise_on_failure=False):
        if state.get("summary_text"):
            return None
        return await super().acompact_state(state, runtime, force=force, raise_on_failure=True)


    async def awrap_tool_call(self, request, handler):
        work, scope, path, files, assistant = _native_tool_source(request)
        result = await handler(request)
        receipt = observe_report_tool(assistant, files, result,
            lambda name, maximum: _read_native_output(work / "home", scope["attempt_id"], name, maximum))
        _publish(path, {**scope, **{key: receipt[key] for key in ("call_id", "name", "result")}})
        return result
