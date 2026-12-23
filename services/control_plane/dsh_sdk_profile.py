"""Explicit Alpha configuration recipe for the installed DSH 0.2.2-rc.5 sdk-minimal.

Generate JSON, a subset of YAML. No host/MCP plugin discovery, secrets, extra
routes or fallback models are accepted as input. A checked profile produces
candidate host controls, never authority to issue or mutate a Kernel order.
"""
import json
from pathlib import Path
import re


DISABLED = ("persistent-pwsh", "persistent-bash", "tool-fs", "tool-working-directory")


def closed_profile(*, model: dict, key_env: str, credential_home: Path, work: Path, store: Path) -> str:
    # The user authorized this one existing account/provider for this Alpha only.
    # The API key is resolved by the official credential service, not read here.
    if (not isinstance(model, dict) or not {"id", "name", "input", "reasoningEfforts"} == set(model)
            or not isinstance(model["id"], str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}", model["id"])
            or not isinstance(model["name"], str) or not 0 < len(model["name"]) <= 128
            or not isinstance(model["input"], list) or not model["input"]
            or not all(isinstance(item, str) and item in {"text","image"} for item in model["input"])
            or not isinstance(model["reasoningEfforts"], dict) or not model["reasoningEfforts"]
            or not all(isinstance(item, str) and re.fullmatch(r"[a-z-]{1,32}", item)
                       for item in model["reasoningEfforts"])
            or not all(value is None or (isinstance(value, str) and re.fullmatch(r"[a-z-]{1,32}", value))
                       for value in model["reasoningEfforts"].values())):
        raise ValueError("expected the selected model's existing allowlisted host fields")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,95}", key_env):
        raise ValueError("expected an environment variable NAME, not a secret")
    for path in (credential_home, work, store):
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
            raise ValueError("expected an existing resolved directory")
    if any(x.is_relative_to(y) or y.is_relative_to(x) for x,y in (
            (work, store), (work, credential_home), (store, credential_home))):
        raise ValueError("working directory, store and credential service must be separate")
    if any(work.iterdir()) or any(store.iterdir()):
        raise ValueError("requires empty dedicated seat directories")
    return json.dumps([
        {"insert": [
            {"id": "alpha-provider", "name": "@deepseek-ai/dsh-llm-pi-ai",
             "config": {"providers": {"openai-direct": {
                 "displayName": "OpenAI", "api": "openai-responses", "baseURL": "https://api.openai.com/v1",
                 "apiKeyEnv": key_env, "models": [model]}}}},
            {"id": "alpha-account", "name": "@deepseek-ai/dsh-credentials-local",
             "config": {"dshHome": str(credential_home)}}]},
        {"id": "llm-deepseek", "disabled": True},
        {"id": "sandbox-policy", "config": {"mode": "read-only", "workspaceRoot": str(work)}},
        {"id": "sessions", "config": {"root": str(store), "compression": "none"}},
        *({"id": name, "disabled": True} for name in DISABLED),
    ], ensure_ascii=True, separators=(",", ":")) + "\n"
