"""Offline graph fixture. Its writer accepts no paths or contents from the model."""
import asyncio
import os
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from deerflow.tools.types import Runtime


FILES = {"brief.md": "# Synthetic weekly sales\r\n\r\nThree units delivered.\r\n",
         "sales.csv": "region,units\r\nNorth,3\r\n"}


@tool
def write_weekly_sales_fixture(runtime: Runtime) -> str:
    """Create the fixed synthetic weekly sales brief and totals in this thread's outputs."""
    home = Path(os.environ["DEER_FLOW_HOME"]).resolve(strict=True)
    outputs = Path(runtime.state["thread_data"]["outputs_path"]).resolve()
    if not home.parent.name.startswith("deerflow-files-") or not outputs.is_relative_to(home) or outputs.name != "outputs":
        raise ValueError("Unexpected fixture output directory")
    outputs.mkdir(parents=True, exist_ok=True)
    for name, content in FILES.items():
        with (outputs / name).open("xb") as f:
            f.write(content.encode("utf8"))
    return "Wrote both synthetic weekly sales outputs."


class WeeklySalesModel(BaseChatModel):
    model: str

    @property
    def _llm_type(self):
        return "offline-weekly-sales-fixture"

    def bind_tools(self, tools, **kwargs):
        names = {t.get("function", t).get("name") if isinstance(t, dict) else t.name for t in tools}
        if not {"write_weekly_sales_fixture", "present_files"}.issubset(names):
            raise ValueError("Required fixture tools missing")
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        completed = {m.name for m in messages if isinstance(m, ToolMessage)}
        if "write_weekly_sales_fixture" not in completed:
            reply = AIMessage(content="", tool_calls=[{"name": "write_weekly_sales_fixture", "id": "write_fixture", "args": {}}])
        elif "present_files" not in completed:
            paths = ["/mnt/user-data/outputs/" + name for name in FILES]
            reply = AIMessage(content="", tool_calls=[{"name": "present_files", "id": "present_fixture",
                                                       "args": {"filepaths": paths}}])
        else:
            reply = AIMessage(content="Weekly sales brief and totals are ready.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


class HeldWeeklySalesModel(WeeklySalesModel):
    """Allow the supervising probe to interrupt its Worker while the graph is running."""

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        home = Path(os.environ["DEER_FLOW_HOME"]).resolve(strict=True)
        if not home.parent.name.startswith("deerflow-files-"):
            raise ValueError("Unexpected recovery fixture directory")
        if not any(isinstance(message, ToolMessage) for message in messages):
            (home / "reached").touch()
            async with asyncio.timeout(90):
                while not (home / "release").exists():
                    await asyncio.sleep(.05)
        return self._generate(messages, stop, run_manager, **kwargs)
