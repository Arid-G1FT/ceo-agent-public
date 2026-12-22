"""Offline scope/summary models and a read-only tool for the official Gateway probe."""
import re
import json

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.types import interrupt

from scripts.deerflow_business_fixture import WeeklySalesModel
from packages.contracts.deerflow_context import canonical, CONTEXT_HEADER, digest

MARKER = r"SCOPE_[0-9a-f]{16}"


def one_marker(text):
    markers = set(re.findall(MARKER, text))
    if len(markers) != 1:
        raise ValueError("Expected exactly one synthetic project marker")
    return markers.pop()


@tool
def read_scope_marker(marker: str, wait_for_input: bool = False, manifest: str = "", facts: str = "") -> str:
    """Read back one fixed-format synthetic scope label. The optional pause has no side effects."""
    if not re.fullmatch(MARKER, marker):
        raise ValueError("Expected a synthetic project marker")
    if (manifest or facts) and not all(re.fullmatch(r"[a-f0-9]{64}", v) for v in (manifest, facts)):
        raise ValueError("Expected two SHA-256 values")
    if wait_for_input and interrupt({"kind": "synthetic_scope", "marker": marker}) != "continue":
        raise ValueError("Unexpected synthetic scope response")
    return "Observed synthetic scope " + marker + (f" CTX_{manifest} FACTS_{facts}" if manifest else "")


class ScopedSalesModel(WeeklySalesModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if not any(isinstance(msg, ToolMessage) and msg.name == "read_scope_marker" for msg in messages):
            text = " ".join(str(m.content) for m in messages if isinstance(m, HumanMessage))
            args = {"marker": one_marker(text), "wait_for_input": "WAIT_AT_CHECKPOINT" in text}
            reply = AIMessage(content="", tool_calls=[{"name": "read_scope_marker", "id": "check_scope", "args": args}])
            return ChatResult(generations=[ChatGeneration(message=reply)])
        return super()._generate(messages, stop, run_manager, **kwargs)


class ScopeSummaryModel(BaseChatModel):
    model: str

    @property
    def _llm_type(self):
        return "offline-scope-summary"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        text = " ".join(str(m.content) for m in messages)
        marker = one_marker(text)
        markers = sorted(set(re.findall(r"(?:CTX|FACTS)_[a-f0-9]{64}", text)))
        reply = AIMessage(content="The read_scope_marker tool recorded " + " ".join([marker, *markers]) + " in this thread.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


class ManifestSalesModel(ScopedSalesModel):
    """Compute a witness from the concrete user message delivered to the offline model."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        fragments = []
        for msg in messages:
            if isinstance(msg, HumanMessage):
                if isinstance(msg.content, str):
                    fragments.append(msg.content)
                else:
                    fragments.extend(block["text"] for block in msg.content if isinstance(block, dict) and "text" in block)
        source, = [s for s in fragments if CONTEXT_HEADER in s]
        wire, _ = json.JSONDecoder().raw_decode(source.split(CONTEXT_HEADER, 1)[1])
        snap = wire["snapshot"]
        if digest(canonical(snap)) != wire["sha256"] or len(snap["upstream"]) != 1:
            raise ValueError("Missing or damaged work-order input")
        upstream, = snap["upstream"]
        if not upstream["evidence_excerpt"] or not upstream["artifacts"]:
            raise ValueError("Expected a pinned upstream evidence summary and artifact reference")
        witness = {name: snap[name] for name in ("responsibility", "authority", "upstream", "output_schema", "constraints")}
        witness["dispatch_grant_id"] = wire["dispatch_grant_id"]
        facts = digest(canonical(witness))
        result = super()._generate(messages, stop, run_manager, **kwargs)
        message = result.generations[0].message
        if message.tool_calls and message.tool_calls[0]["name"] == "read_scope_marker":
            message.tool_calls[0]["args"].update(manifest=wire["sha256"], facts=facts)
        elif not message.tool_calls:
            message.content += f" CTX_{wire['sha256']} FACTS_{facts}"
        return result
