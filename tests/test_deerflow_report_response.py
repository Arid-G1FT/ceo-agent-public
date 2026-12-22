"""Synthetic Provider responses for the host's bounded report projection."""

import json

import pytest

from packages.contracts import deerflow_report
from packages.contracts.deerflow_context import canonical
from tests.test_deerflow_report_contract import FILES, write_turn


USAGE = {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}
TEXT = {"role": "assistant", "content": "The approved report is ready."}


def response(message=None, *, finish="stop", **extras):
    return {"id": "report_1", "object": "chat.completion", "created": 0, "model": "deepseek-v4-pro",
            "usage": dict(USAGE), "choices": [{"index": 0, "finish_reason": finish,
                                            "message": dict(TEXT if message is None else message)}], **extras}


def parse(document, completed_turns, *, purpose="lead"):
    raw = document if isinstance(document, bytes) else json.dumps(document, ensure_ascii=False).encode("utf-8")
    return deerflow_report.parse_report_response(raw, FILES, purpose=purpose, completed_turns=completed_turns,
                                                reserved_tokens=8192)


@pytest.fixture
def report_turns():
    markdown, markdown_observations = write_turn()
    csv, csv_observations = write_turn("sales.csv", "region,units\nSouth,17\n", "call_2")
    writes = [deerflow_report.verify_report_tools(markdown, FILES, markdown_observations),
              deerflow_report.verify_report_tools(csv, FILES, csv_observations)]
    present = {"role": "assistant", "content": "", "tool_calls": [{"id": "call_3", "type": "function",
        "function": {"name": "present_files", "arguments": json.dumps({"filepaths": sorted(FILES)})}}]}
    observations = [*markdown_observations, *csv_observations]
    presented = deerflow_report.verify_report_tools(present, FILES, [{
        "call_id": "call_3", "name": "present_files", "result": {"files": [item["result"] for item in observations]},
        "files": {name: data for item in observations for name, data in item["files"].items()},
    }])
    return writes, present, presented


def test_write_responses_normalize_null_content_and_publish_only_projected_fields(report_turns):
    writes, _, _ = report_turns
    for index, turn in enumerate(writes):
        verified = turn["assistant"]
        call, = verified["tool_calls"]
        arguments = json.loads(call["function"]["arguments"])
        raw_call = {**call, "function": {**call["function"], "arguments": json.dumps(arguments, indent=2)}}
        document = response({**verified, "content": None, "tool_calls": [raw_call]}, finish="tool_calls",
                            system_fingerprint="synthetic-provider-metadata")
        document["choices"][0]["logprobs"] = None
        document["usage"]["prompt_cache_hit_tokens"] = 0
        raw, usage = parse(document, writes[:index])
        expected = response(verified, finish="tool_calls")
        assert raw == canonical(expected).encode("utf-8")
        assert usage == USAGE


def test_summary_returns_text_only_after_completed_tool_turn(report_turns):
    writes, _, _ = report_turns
    message = {"role": "assistant", "content": "South delivered 17 units."}
    document = response({**message, "tool_calls": None})
    document["usage"] = {"prompt_tokens": 12, "completion_tokens": 2048, "total_tokens": 2060}
    raw, usage = parse(document, writes[:1], purpose="summary")
    assert json.loads(raw)["choices"] == [{"index": 0, "finish_reason": "stop", "message": message}]
    assert usage == document["usage"] == json.loads(raw)["usage"]


def test_present_then_final_completes_lead_in_order(report_turns):
    writes, present, presented = report_turns
    raw, _ = parse(response(present, finish="tool_calls"), writes)
    assert json.loads(raw)["choices"][0]["message"] == presented["assistant"]
    raw, _ = parse(response(), [*writes, presented])
    assert json.loads(raw)["choices"][0]["message"] == TEXT


def test_lead_cannot_stop_before_verified_presentation(report_turns):
    writes, _, _ = report_turns
    for history in ([], writes):
        with pytest.raises(ValueError):
            parse(response(), history)


def test_lead_rejects_early_present_repeated_file_or_call_id_and_tool_after_present(report_turns):
    writes, present, presented = report_turns
    duplicate, _ = write_turn(call_id="duplicate_write")
    reused_id, _ = write_turn("sales.csv", "region,units\nSouth,17\n", "call_1")
    for message, history in ((present, writes[:1]), (duplicate, writes[:1]), (reused_id, writes[:1]),
                             (present, [*writes, presented])):
        with pytest.raises(ValueError):
            parse(response(message, finish="tool_calls"), history)


def test_tool_response_requires_one_approved_call():
    message, _ = write_turn()
    call, = message["tool_calls"]
    unapproved = {**call, "function": {**call["function"], "name": "unapproved_tool"}}
    for calls in ([call, call], [unapproved]):
        with pytest.raises(ValueError):
            parse(response({**message, "tool_calls": calls}, finish="tool_calls"), [])


def test_summary_rejects_no_source_tools_and_unknown_purpose(report_turns):
    writes, _, _ = report_turns
    tool, _ = write_turn("sales.csv", "region,units\nSouth,17\n", "call_4")
    for document, history, purpose in ((response(), [], "summary"),
            (response(tool, finish="tool_calls"), writes[:1], "summary"), (response(), writes, "other")):
        with pytest.raises(ValueError):
            parse(document, history, purpose=purpose)


def test_rejects_bad_provider_metadata(report_turns):
    writes, _, presented = report_turns
    for changes in ({"object": "chat.completion.chunk"}, {"id": "bad/id"}, {"created": False},
                    {"created": 2**63}, {"model": "wrong-model"}):
        with pytest.raises(ValueError):
            parse(response(**changes), [*writes, presented])


def test_rejects_multiple_choices_and_noninteger_index(report_turns):
    writes, _, presented = report_turns
    choice, = response()["choices"]
    for choices in ([choice, choice], [{**choice, "index": False}]):
        with pytest.raises(ValueError):
            parse(response(choices=choices), [*writes, presented])


def test_usage_rejects_nonintegers_invalid_counts_and_over_budget_output(report_turns):
    writes, _, presented = report_turns
    for prompt, completion, total in ((True, 5, 6), (0, 5, 5), (12, -1, 11), (12, 2049, 2061), (12, 5, 18)):
        usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}
        with pytest.raises(ValueError):
            parse(response(usage=usage), [*writes, presented])


def test_rejects_duplicate_json_members_nonfinite_values_and_non_utf8(report_turns):
    writes, _, presented = report_turns
    raw = json.dumps(response()).encode("utf-8")
    for invalid in (raw.replace(b'"index": 0', b'"index": 0, "index": 0'),
                    raw.replace(b'"created": 0', b'"created": NaN'), raw.replace(b"approved", b"\xff")):
        assert invalid != raw
        with pytest.raises(ValueError):
            parse(invalid, [*writes, presented])


def test_response_size_counts_raw_bytes_at_inclusive_limit(report_turns):
    writes, _, presented = report_turns
    raw = canonical(response()).encode("utf-8").ljust(65536, b" ")
    assert parse(raw, [*writes, presented])[1] == USAGE
    with pytest.raises(ValueError):
        parse(raw + b" ", [*writes, presented])


def test_rejects_empty_oversized_and_truncated_text_and_oversized_tool_content(report_turns):
    writes, _, presented = report_turns
    for document in (response({**TEXT, "content": "  "}), response({**TEXT, "content": "é" * 8193}),
                     response(finish="length")):
        with pytest.raises(ValueError):
            parse(document, [*writes, presented])
    message, _ = write_turn()
    with pytest.raises(ValueError):
        parse(response({**message, "content": "é" * 4097}, finish="tool_calls"), [])


def test_rejects_legacy_function_invalid_reasoning_and_sensitive_metadata(report_turns):
    writes, _, presented = report_turns
    for document in (response({**TEXT, "function_call": {"name": "legacy"}}),
                     response({**TEXT, "reasoning_content": "unexpected reasoning"}),
                     response({**TEXT, "reasoning_content": {"unexpected": "shape"}}),
                     response(authorization="synthetic placeholder")):
        with pytest.raises(ValueError):
            parse(document, [*writes, presented])


def test_response_must_fit_the_actual_reserved_total_without_clipping_usage(report_turns):
    writes, _, presented = report_turns
    document = response(usage={"prompt_tokens": 4999, "completion_tokens": 1, "total_tokens": 5000})
    args = dict(purpose="lead", completed_turns=[*writes, presented], reserved_tokens=5000)
    raw, usage = deerflow_report.parse_report_response(canonical(document).encode(), FILES, **args)
    assert usage == document["usage"] == json.loads(raw)["usage"]
    document["usage"] = {"prompt_tokens": 5000, "completion_tokens": 1, "total_tokens": 5001}
    with pytest.raises(ValueError):
        deerflow_report.parse_report_response(canonical(document).encode(), FILES, **args)
    assert document["usage"]["total_tokens"] == 5001
    for bound in (True, 0, -1):
        with pytest.raises(ValueError):
            deerflow_report.parse_report_response(canonical(response()).encode(), FILES,
                **{**args, "reserved_tokens": bound})


def test_sensitive_extension_keys_cannot_enter_the_original_response_cache(report_turns):
    writes, _, presented = report_turns
    document = response(extra={"nested": [{"Bearer synthetic": 1}]})
    with pytest.raises(ValueError):
        parse(document, [*writes, presented])


def test_deep_tool_arguments_use_the_same_rejection_contract():
    message, _ = write_turn()
    message["tool_calls"][0]["function"]["arguments"] = "[" * 1100 + "0" + "]" * 1100
    with pytest.raises(ValueError):
        parse(response(message, finish="tool_calls"), [])

def test_real_provider_single_zero_index_projects_to_canonical_tool_call():
    message, _ = write_turn()
    call, = message["tool_calls"]
    raw, usage = parse(response({**message, "tool_calls": [{**call, "index": 0}]}, finish="tool_calls"), [])
    baseline, baseline_usage = parse(response(message, finish="tool_calls"), [])
    assert raw == baseline and usage == baseline_usage
    assert usage == USAGE
    for extras in ({"index": False}, {"index": 1}, {"index": "0"}, {"index": None},
                   {"index": 0, "unverified": "ignored is not allowed"}):
        with pytest.raises(ValueError):
            parse(response({**message, "tool_calls": [{**call, **extras}]}, finish="tool_calls"), [])
    with pytest.raises(ValueError):
        parse(response({**message, "tool_calls": [{**call, "index": 0}, {**call, "index": 0}]},
                       finish="tool_calls"), [])
    # The canonical native observation contract must still reject this external field.
    with pytest.raises(ValueError):
        deerflow_report.verify_report_tools({**message, "tool_calls": [{**call, "index": 0}]}, FILES, [])
