"""Use a synthetic journal to exercise a nameless presenter and two named writers."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.master_deerflow_container_probe import verify_messages

SOURCE = Path(__file__).parent / "fixtures" / "synthetic_presenter_messages.json"
OUTPUTS = {"brief.md": b"# North sales\n\nNorth delivered 3 units.\n",
           "sales.csv": b"region,units\r\nNorth,3\r\n"}


def native_page():
    page = json.loads(SOURCE.read_text("utf8"))
    row = page["data"][0]
    return page, row["thread_id"], row["run_id"]


def test_pinned_presenter_without_name_is_bound_by_call_id():
    page, attempt, run = native_page()
    proof = verify_messages(page, attempt, run, OUTPUTS)
    assert [item["name"] for item in proof] == ["write_approved_file", "write_approved_file", "present_files"]
    assert all(item["result_seq"] > item["call_seq"] for item in proof)


@pytest.mark.parametrize("field,value", [
    ("tool_call_id", "foreign"), ("name", "different_tool"), ("status", "error"),
    ("content", "Error: presentation denied"),
])
def test_presenter_mismatch_is_still_rejected(field, value):
    page, attempt, run = native_page()
    page = deepcopy(page)
    presenter = next(row["content"] for row in page["data"]
                     if row["event_type"] == "llm.tool.result" and row["content"]["tool_call_id"] == "present")
    presenter[field] = value
    with pytest.raises(ValueError, match="Tool result"):
        verify_messages(page, attempt, run, OUTPUTS)


def test_native_writer_requires_its_recorded_name():
    page, attempt, run = native_page()
    writer = next(row["content"] for row in page["data"] if row["event_type"] == "llm.tool.result")
    writer["name"] = None
    with pytest.raises(ValueError, match="Tool result"):
        verify_messages(page, attempt, run, OUTPUTS)
