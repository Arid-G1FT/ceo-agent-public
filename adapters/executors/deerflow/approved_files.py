"""DeerFlow native tool, loaded only in the official graph environment."""
from deerflow.tools.types import Runtime
from langchain_core.tools import tool

from adapters.executors.deerflow.output_writer import write_bound_output
from adapters.executors.deerflow.lifecycle_observer import note_tool_runtime


@tool
def write_approved_file(name: str, content: str, runtime: Runtime) -> dict:
    """Save complete Markdown or CSV UTF-8 content under an exact filename approved in this work order."""
    thread_id = (runtime.config.get("configurable") or {}).get("thread_id")
    context_thread = (runtime.context or {}).get("thread_id")
    if not thread_id or (context_thread and context_thread != thread_id):
        raise ValueError("Missing or inconsistent thread ownership")
    note_tool_runtime(runtime)
    return write_bound_output(thread_id, runtime.state["thread_data"]["outputs_path"], name, content)
