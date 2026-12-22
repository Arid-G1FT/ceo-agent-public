"""Read the single public challenge provisioned by the isolated DeerFlow validation run."""
import os
import re
import stat
from pathlib import Path

from langchain_core.tools import ToolException, tool
from pydantic import BaseModel, ConfigDict, StrictInt


class RecordQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: StrictInt


@tool(args_schema=RecordQuery)
def lookup_synthetic_record(record_id: int) -> str:
    """Look up a synthetic validation record by its integer ID and return its public marker."""
    if record_id != 7:
        raise ToolException("Unknown synthetic record.")
    unavailable = "Synthetic record unavailable."
    home = Path(os.environ.get("DEER_FLOW_HOME", ""))
    if not home.is_absolute():
        raise ToolException(unavailable)
    path = home / "validation-record-7.txt"
    try:
        directory = home.lstat()
        expected = path.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or not stat.S_ISREG(expected.st_mode)
                or any(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                       for info in (directory, expected))):
            raise ToolException(unavailable)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as source:
            opened = os.fstat(source.fileno())
            if not os.path.samestat(expected, opened) or opened.st_nlink != 1:
                raise ToolException(unavailable)
            content = source.read(257)
    except OSError:
        raise ToolException(unavailable) from None
    match = re.fullmatch(rb"(DF_SAMPLE_[0-9]+)(?:\r?\n)?", content)
    if len(content) > 256 or not match:
        raise ToolException(unavailable)
    return match[1].decode("ascii")
