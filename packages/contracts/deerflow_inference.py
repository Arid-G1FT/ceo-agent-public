"""Versioned host-owned text inference policy for the isolated Gateway."""
from hashlib import sha256
import json

from packages.contracts.secrets import contains_secret


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def inference_policy():
    # A fresh value keeps caller changes from altering the approved policy.
    return {
        "schema_version": "deerflow-text-egress/v1",
        "provider": "deepseek", "model": "deepseek-v4-pro",
        "endpoint": "https://api.deepseek.com/chat/completions",
        "system_message": "Complete only the user's approved task. Respond in plain text. Do not call tools.",
        "parameters": {"max_tokens": 128, "temperature": 0, "stream": False, "n": 1,
                       "thinking": {"type": "disabled"}},
        "tools": [], "max_turns": 1, "max_input_bytes": 8192,
        "max_request_bytes": 12288, "max_response_bytes": 65536,
    }


def inference_policy_sha256():
    return sha256(_encode(inference_policy())).hexdigest()


def inference_turn_digest(run_id, body_sha256):
    return sha256(_encode({"run_id": run_id, "body_sha256": body_sha256,
                           "egress_policy_sha256": inference_policy_sha256(), "turn": 1})).hexdigest()


def build_inference_request(prompt):
    """The caller supplies the Kernel-approved prompt, never a container HTTP body."""
    policy = inference_policy()
    if (not isinstance(prompt, str) or not prompt.strip()
            or len(prompt.encode("utf-8")) > policy["max_input_bytes"] or contains_secret(prompt)):
        raise ValueError("Invalid approved inference prompt")
    body = _encode({"model": policy["model"], **policy["parameters"], "messages": [
        {"role": "system", "content": policy["system_message"]}, {"role": "user", "content": prompt},
    ]})
    if len(body) > policy["max_request_bytes"]:
        raise ValueError("Encoded inference request exceeds policy limit")
    return body
