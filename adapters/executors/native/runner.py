"""One local invocation, launched only by the trusted operator's supervisor."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys


def command(harness, executable, model):
    if not Path(executable).is_absolute() or not model or model.startswith("-"):
        raise ValueError("an absolute trusted program and explicit model are required")
    if harness == "codex":
        return [str(executable), "exec", "--json", "--ephemeral", "--ignore-user-config",
                "--skip-git-repo-check", "--sandbox", "read-only", "--model", model, "-"]
    if harness == "claude-code":
        return [str(executable), "-p", "--bare", "--disable-slash-commands", "--output-format", "json", "--model", model,
                "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--no-session-persistence", "--max-turns", "1"]
    raise ValueError("unknown CLI adapter")


def decode(harness, raw):
    """Require success and a provider session. Never infer either from a process exit code."""
    digest = sha256(raw.encode("utf8")).hexdigest()
    if harness == "codex":
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        starts = [e for e in events if e.get("type") == "thread.started"]
        messages = [e["item"] for e in events if e.get("type") == "item.completed"
                    and e.get("item", {}).get("type") == "agent_message"]
        if (len(starts) != 1 or not messages or events[-1].get("type") != "turn.completed"
                or any(e.get("type") in ("turn.failed", "error") for e in events)):
            raise ValueError("incomplete or ambiguous Codex stream")
        if len(messages) > 1 and (messages[-1].get("phase") != "final_answer" or any(
                m.get("phase") != "commentary" or not isinstance(m.get("text"), str)
                or any(marker in m["text"] for marker in ("{", "```", "<<<FILE>>>")) for m in messages[:-1])):
            raise ValueError("ambiguous Codex messages before final answer")
        sid, value = starts[0].get("thread_id"), messages[-1].get("text")
        run, usage = messages[-1].get("id"), events[-1].get("usage") or {}
    elif harness == "claude-code":
        result = json.loads(raw)
        if result.get("type") != "result" or result.get("subtype") != "success" or result.get("is_error") is not False:
            raise ValueError("incomplete Claude Code response")
        sid, value = result.get("session_id"), result.get("result")
        run, usage = result.get("uuid"), result.get("usage") or {}
    elif harness == "antigravity":
        result = json.loads(raw)
        sid, value = result.get("conversation_id"), result.get("text")
        run, usage = result.get("response_id"), result.get("usage") or {}
    else:
        raise ValueError("unsupported native execution")
    if not isinstance(sid, str) or not sid.strip() or not isinstance(value, str) or not value.strip():
        raise ValueError("provider session and final message required")
    measured = {"status": "UNAVAILABLE"}
    keys = ["input_tokens", "output_tokens"]
    if harness == "claude-code":
        keys.extend(k for k in ("cache_read_input_tokens", "cache_creation_input_tokens") if k in usage)
    if all(type(usage.get(k)) is int and usage[k] >= 0 for k in keys):
        measured = {"status": "OBSERVED", "input_tokens": sum(usage[k] for k in keys if k != "output_tokens"),
                    "output_tokens": usage["output_tokens"], "source_ref": harness + ":receipt:" + digest}
    return {"native_session_id": sid, "native_run_ref": run or None, "receipt_sha256": digest,
            "text": value, "usage": measured}


def gemini_usage(usage):
    prompt = getattr(usage, "prompt_token_count", None)
    total = getattr(usage, "total_token_count", None)
    candidates = getattr(usage, "candidates_token_count", None)
    if (type(prompt) is not int or type(total) is not int or not 0 <= prompt <= total
            or candidates is not None and (type(candidates) is not int or not 0 <= candidates <= total - prompt)):
        return {}
    return {"input_tokens": prompt, "output_tokens": total - prompt}


async def antigravity(model, prompt):
    from google.antigravity import Agent, CapabilitiesConfig, LocalAgentConfig, types
    config = LocalAgentConfig(model=model, capabilities=CapabilitiesConfig(enabled_tools=[]),
        budget_config=types.BudgetConfig(max_model_calls=1),
        retry_config=types.RetryConfig(api_retry=types.ModelAPIRetryConfig(max_retries=0)))
    async with Agent(config) as agent:
        response = await agent.chat(prompt)
        value = await response.text()
        usage = getattr(response, "usage_metadata", None)
        return json.dumps({"conversation_id": agent.conversation.conversation_id, "text": value,
            "response_id": getattr(response, "response_id", None),
            "usage": gemini_usage(usage)})


def main():
    harness, executable, model = sys.argv[1:]
    prompt = Path("request.json").read_text(encoding="utf8")
    if harness == "antigravity":
        raw = asyncio.run(antigravity(model, prompt))
    else:
        process = subprocess.run(command(harness, executable, model), input=prompt.encode("utf8"),
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        raw = process.stdout.decode("utf8")
    receipt = decode(harness, raw)
    Path("reply.json").write_text(json.dumps(receipt), encoding="utf8")


if __name__ == "__main__":
    main()
