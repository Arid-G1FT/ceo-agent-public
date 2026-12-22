"""Offline model that converts the current synthetic input into two different business files."""
import re

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class RegionalSalesModel(BaseChatModel):
    model: str

    @property
    def _llm_type(self):
        return "offline-regional-sales"

    def bind_tools(self, tools, **kwargs):
        names = {t.get("function", t)["name"] if isinstance(t, dict) else t.name for t in tools}
        if names != {"write_approved_file", "present_files"}:
            raise ValueError("Expected exactly the approved writer and presenter")
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        facts = {match for m in messages if isinstance(m, HumanMessage)
                 for match in re.findall(r"REGION=(North|South); UNITS=([0-9]{1,3})", str(m.content))}
        if len(facts) != 1:
            raise ValueError("Expected the scoped regional input")
        region, units = facts.pop()
        outputs = {"brief.md": f"# {region} sales\n\n{region} delivered {units} units.\n",
                   "sales.csv": f"region,units\r\n{region},{units}\r\n"}
        results = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
        if any(m.status == "error" for m in results.values()):
            raise ValueError("Dedicated file tool failed: " + str(next(m.content for m in results.values() if m.status == "error"))[:240])
        if "writer-0" not in results:
            calls = [{"id": f"writer-{i}", "name": "write_approved_file", "args": {"name": k, "content": v}}
                     for i, (k, v) in enumerate(outputs.items())]
            reply = AIMessage(content="", tool_calls=calls)
        elif "present" not in results:
            reply = AIMessage(content="", tool_calls=[{"id": "present", "name": "present_files",
                "args": {"filepaths": ["/mnt/user-data/outputs/" + k for k in outputs]}}])
        else:
            reply = AIMessage(content="Both regional files are ready.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


class CheckpointSalesModel(RegionalSalesModel):
    """Pause in the fixed informational tool before producing regional files."""

    def bind_tools(self, tools, **kwargs):
        names = {t.get("function", t)["name"] if isinstance(t, dict) else t.name for t in tools}
        if names != {"write_approved_file", "present_files", "read_scope_marker"}:
            raise ValueError("Expected exactly the checkpoint writer tools")
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if not any(isinstance(message, ToolMessage) and message.name == "read_scope_marker" for message in messages):
            from scripts.deerflow_scoped_fixture import one_marker

            text = " ".join(str(message.content) for message in messages if isinstance(message, HumanMessage))
            reply = AIMessage(content="", tool_calls=[{"name": "read_scope_marker", "id": "checkpoint-scope",
                              "args": {"marker": one_marker(text), "wait_for_input": True}}])
            return ChatResult(generations=[ChatGeneration(message=reply)])
        return super()._generate(messages, stop, run_manager, **kwargs)
