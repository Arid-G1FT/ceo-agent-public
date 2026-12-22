"""Only the host's versioned single-turn text policy may construct outbound bytes."""
from hashlib import sha256
import json

import pytest
from pydantic import ValidationError

from packages.contracts.deerflow_inference import (
    build_inference_request, inference_policy, inference_policy_sha256,
)
from packages.contracts.v2 import DeerFlowExecutionManifest
from tests.test_deerflow_container_manifest import execution_manifest


def test_policy_hash_covers_the_entire_fixed_policy_and_is_not_mutable_by_callers():
    policy = inference_policy()
    encoded = json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    assert inference_policy_sha256() == sha256(encoded).hexdigest()
    assert policy["max_turns"] == 1 and policy["tools"] == []
    assert policy["endpoint"] == "https://api.deepseek.com/chat/completions"
    assert policy["model"] == "deepseek-v4-pro"
    assert policy["max_input_bytes"] == 8192 and policy["max_response_bytes"] == 65536
    policy["parameters"]["max_tokens"] = 999999
    policy["tools"].append({"function": "unapproved"})
    assert inference_policy_sha256() == sha256(encoded).hexdigest()


def test_request_is_built_only_from_fixed_policy_and_approved_prompt():
    prompt = "Reply with exactly the synthetic marker DF_SAMPLE_7341."
    raw = build_inference_request(prompt)
    policy = inference_policy()
    body = json.loads(raw)
    assert body == {"model": "deepseek-v4-pro", "messages": [
        {"role": "system", "content": policy["system_message"]}, {"role": "user", "content": prompt}],
        "max_tokens": 128, "temperature": 0, "stream": False, "n": 1, "thinking": {"type": "disabled"}}
    assert isinstance(raw, bytes) and raw == build_inference_request(prompt)
    assert not {"tools", "url", "headers", "api_key", "authorization"} & body.keys()


@pytest.mark.parametrize("prompt", [None, {}, "", "  ", "x" * 8193, "中" * 2731,
                                    "api_key: synthetic-private-value"])
def test_invalid_or_sensitive_input_never_becomes_an_outbound_body(prompt):
    with pytest.raises(ValueError):
        build_inference_request(prompt)


def test_prompt_limit_counts_utf8_bytes_and_preserves_exact_authorized_text():
    prompt = "中" * 2730 + "ab"
    assert len(prompt.encode()) == 8192
    assert json.loads(build_inference_request(prompt))["messages"][-1]["content"] == prompt


def test_optional_policy_pin_preserves_historical_manifest_and_freezes_new_policy():
    old = execution_manifest()
    assert DeerFlowExecutionManifest.model_validate(old).model_dump(mode="json") == old
    new = {**old, "egress_policy_sha256": inference_policy_sha256()}
    assert DeerFlowExecutionManifest.model_validate(new).model_dump(mode="json") == new


@pytest.mark.parametrize("value", ["A" * 64, "g" * 64, "a" * 63, True])
def test_manifest_rejects_invalid_policy_digest(value):
    with pytest.raises(ValidationError):
        DeerFlowExecutionManifest.model_validate({**execution_manifest(), "egress_policy_sha256": value})
