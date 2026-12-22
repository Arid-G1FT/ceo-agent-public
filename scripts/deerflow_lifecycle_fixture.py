"""Observe the official local execution lease for one synthetic Run."""
import asyncio
import json
import os
from pathlib import Path

from deerflow.sandbox.tools import ensure_sandbox_initialized_async
from deerflow.tools.types import Runtime
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from adapters.executors.deerflow.lifecycle_observer import note_tool_runtime


@tool
async def observe_local_execution(runtime: Runtime) -> str:
    """Check that the current thread can acquire its approved local execution lease."""
    await ensure_sandbox_initialized_async(runtime)
    note_tool_runtime(runtime)
    return "ready"


class LocalExecutionModel(BaseChatModel):
    model: str

    @property
    def _llm_type(self):
        return "offline-local-execution-lease"

    def bind_tools(self, tools, **kwargs):
        names = {t.get("function", t)["name"] if isinstance(t, dict) else t.name for t in tools}
        if names != {"observe_local_execution"}:
            raise ValueError("Expected only the approved lease observer")
        return self

    def _generate(self, *args, **kwargs):
        raise RuntimeError("Lifecycle model requires the real async graph")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        observed = next((m for m in messages if isinstance(m, ToolMessage)), None)
        if observed is None:
            reply = AIMessage(content="", tool_calls=[{"id": "lease", "name": "observe_local_execution", "args": {}}])
        else:
            content = observed.content
            if isinstance(content, str) and content.startswith("{"):
                content = json.loads(content).get("content")
            if observed.status != "success" or content != "ready":
                raise ValueError("Owned local execution could not start: " + str(observed.content)[:180])
            async with asyncio.timeout(45):
                while not (Path(os.environ["DEER_FLOW_HOME"]) / "release").is_file():
                    await asyncio.sleep(.05)
            reply = AIMessage(content="The synthetic local execution finished.")
        return ChatResult(generations=[ChatGeneration(message=reply)])
