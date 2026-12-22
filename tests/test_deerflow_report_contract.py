"""Host-rebuilt report turns must preserve approved inputs and verified tool receipts."""
import copy
import hashlib
import json

import pytest

from packages.contracts.deerflow_report import (
    build_report_request, report_policy, report_policy_sha256, verify_report_tools,
)


FILES = {"brief.md": {"max_bytes": 8192, "content_type": "text/markdown"},
         "sales.csv": {"max_bytes": 4096, "content_type": "text/csv"}}
PROMPT = "Write the approved South sales report. South delivered 17 units. No external actions."


def write_turn(name="brief.md", content="# South sales\n\nSouth delivered 17 units.\n", call_id="call_1"):
    raw = content.encode("utf-8")
    message = {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function",
        "function": {"name": "write_approved_file", "arguments": json.dumps({"name": name, "content": content})}}]}
    observations = [{"call_id": call_id, "name": "write_approved_file", "result": {
        "path": "/mnt/user-data/outputs/" + name, "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(), "content_type": FILES[name]["content_type"]},
        "files": {name: raw}}]
    return message, observations


def test_report_policy_is_separate_from_immutable_text_v1():
    from packages.contracts.deerflow_inference import inference_policy
    policy = report_policy()
    assert policy["schema_version"] == "deerflow-report-egress/v2"
    assert policy["max_turns"] == 6 and policy["max_summaries"] == 1
    assert policy["endpoint"] == "https://api.deepseek.com/chat/completions"
    assert len(report_policy_sha256()) == 64
    assert inference_policy()["max_turns"] == 1 and inference_policy()["tools"] == []
    policy["max_turns"] = 100
    assert report_policy()["max_turns"] == 6


def test_initial_request_has_only_host_approved_prompt_and_two_fixed_tools():
    body = json.loads(build_report_request(PROMPT, FILES, []))
    assert body["model"] == "deepseek-v4-pro" and body["stream"] is False
    assert body["messages"][-1] == {"role": "user", "content": PROMPT}
    assert {item["function"]["name"] for item in body["tools"]} == {"write_approved_file", "present_files"}
    assert body["parallel_tool_calls"] is False


def test_continuation_rebuilds_only_verified_tool_acknowledgement():
    message, observations = write_turn()
    verified = verify_report_tools(message, FILES, observations)
    body = json.loads(build_report_request(PROMPT, FILES, [verified]))
    assert body["messages"][2] == verified["assistant"]
    assert body["messages"][3]["tool_call_id"] == "call_1"
    assert json.loads(body["messages"][3]["content"])["sha256"] == observations[0]["result"]["sha256"]
    assert "files" not in body["messages"][3]


@pytest.mark.parametrize("drift", ["no_result", "id", "name", "size", "hash", "bytes", "extra_file", "duplicate"])
def test_tool_completion_requires_exact_call_and_independently_read_file(drift):
    message, observations = write_turn()
    if drift == "no_result": observations = []
    elif drift == "id": observations[0]["call_id"] = "other"
    elif drift == "name": observations[0]["name"] = "present_files"
    elif drift == "size": observations[0]["result"]["bytes"] += 1
    elif drift == "hash": observations[0]["result"]["sha256"] = "0" * 64
    elif drift == "bytes": observations[0]["files"]["brief.md"] += b"tampered"
    elif drift == "extra_file": observations[0]["files"]["outside.md"] = b"private"
    else: observations.append(copy.deepcopy(observations[0]))
    with pytest.raises(ValueError): verify_report_tools(message, FILES, observations)


@pytest.mark.parametrize("name,args", [
    ("shell", {"command": "whoami"}),
    ("write_approved_file", {"name": "../outside.md", "content": "x"}),
    ("write_approved_file", {"name": "brief.md", "content": "x", "extra": True}),
    ("present_files", {"filepaths": ["outside.md"]}),
])
def test_unapproved_tools_and_parameters_are_rejected(name, args):
    message, observations = write_turn()
    message["tool_calls"][0]["function"] = {"name": name, "arguments": json.dumps(args)}
    with pytest.raises(ValueError): verify_report_tools(message, FILES, observations)


def test_repeated_call_identity_cannot_create_another_history_turn():
    message, observations = write_turn()
    verified = verify_report_tools(message, FILES, observations)
    with pytest.raises(ValueError): build_report_request(PROMPT, FILES, [verified, verified])


def test_modified_verified_history_does_not_pass_its_digest():
    message, observations = write_turn()
    verified = verify_report_tools(message, FILES, observations)
    verified["assistant"]["tool_calls"][0]["function"]["arguments"] = "{}"
    with pytest.raises(ValueError): build_report_request(PROMPT, FILES, [verified])


def test_summary_request_has_no_tools_and_does_not_replace_immutable_contract():
    message, observations = write_turn()
    verified = verify_report_tools(message, FILES, observations)
    body = json.loads(build_report_request(PROMPT, FILES, [verified], purpose="summary"))
    assert "tools" not in body and "parallel_tool_calls" not in body
    assert PROMPT in body["messages"][1]["content"]
    assert verified["sha256"] in body["messages"][1]["content"]
    assert "data" in body["messages"][0]["content"].lower()


@pytest.mark.parametrize("prompt", ["", "x" * 16385, "sk-" + "a" * 64])
def test_unapproved_prompt_size_and_secret_are_rejected(prompt):
    with pytest.raises(ValueError): build_report_request(prompt, FILES, [])


def test_unknown_purpose_and_empty_summary_source_are_rejected():
    with pytest.raises(ValueError): build_report_request(PROMPT, FILES, [], purpose="network")
    with pytest.raises(ValueError): build_report_request(PROMPT, FILES, [], purpose="summary")
