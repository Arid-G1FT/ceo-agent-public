"""Content-free RunJournal evidence shared by the DeerFlow worker and Kernel."""
import re
from pathlib import PureWindowsPath
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, Field

from packages.contracts.v2 import Contract


EVENT_PAGE_SIZE = 128
OUTPUT_TYPES = {".md": "text/markdown", ".csv": "text/csv", ".tsv": "text/tab-separated-values",
                ".txt": "text/plain", ".json": "application/json"}


def current_deerflow_run(attempt):
    """The original binding remains the root even when an approved checkpoint creates a child Run."""
    return attempt.get("deerflow_current_run_id") or attempt.get("deerflow_run_id")


def output_files(names):
    normalized = {name.casefold() for name in names}
    if len(normalized) != len(names) or normalized.intersection({"deerflow-run.json", "deerflow-output.txt"}):
        raise ValueError("Duplicate or reserved DeerFlow output name")
    for name in names:
        if (not re.fullmatch(r"[\w-][\w .()-]{0,115}\.[A-Za-z]+", name)
                or "." + name.rsplit(".", 1)[-1].lower() not in OUTPUT_TYPES):
            raise ValueError("Expected a plain UTF-8 document filename")
    return names


OutputFiles = Annotated[list[str], Field(max_length=16), AfterValidator(output_files)]
OutputByteLimits = Annotated[dict[str, Annotated[int, Field(strict=True, ge=1, le=200_000)]], Field(max_length=16)]


def writer_files(names, limits, context):
    if not limits:
        return {}
    if context != "work-order/v1" or set(output_files(names)) != set(limits):
        raise ValueError("Output byte limits require a scoped work order and all approved filenames")
    files = {}
    for name in names:
        suffix = PureWindowsPath(name).suffix.lower()
        limit = limits[name]
        if (suffix not in (".md", ".csv") or PureWindowsPath(name).is_reserved()
                or type(limit) is not int or not 1 <= limit <= 200_000):
            raise ValueError("Expected a plain Markdown or CSV filename and a bounded UTF-8 byte limit")
        files[name] = {"content_type": OUTPUT_TYPES[suffix], "max_bytes": limit}
    return files


EventKind = Literal[
    "run.start", "run.end", "run.error", "run.delivery", "run.terminal",
    "llm.human.input", "llm.ai.response", "llm.tool.result", "llm.error", "context:memory",
    "subagent.start", "subagent.step", "subagent.end", "workspace_changes",
    "middleware:guardrail", "middleware:loop_detection", "middleware:safety_termination",
    "middleware:skill_activation", "middleware:skill_secrets", "middleware:tool_promotion",
    "middleware:tool_progress", "middleware:summarize", "other",
]


class DeerFlowEvent(Contract):
    seq: int = Field(strict=True, gt=0)
    event_type: EventKind
    source_type_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    occurred_at: AwareDatetime
