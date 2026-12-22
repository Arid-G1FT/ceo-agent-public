"""C37: exercise the fixed official middleware in its isolated dependency runtime."""

from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".tools/deerflow-ec3f3d4/backend/.venv/Scripts/python.exe"


def test_broker_accepts_only_exact_fixed_middleware_transformation():
    result = subprocess.run([str(PYTHON), "-B", str(Path(__file__).resolve()), "--probe"],
                            cwd=ROOT, capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "FIXED_MIDDLEWARE_BROKER_OK cases=9"


def _probe():
    import asyncio
    from hashlib import sha256
    import json
    import os
    from types import SimpleNamespace
    from unittest.mock import patch
    from uuid import UUID, uuid5

    os.environ.update(PYTHON_DOTENV_DISABLED="1", LANGSMITH_TRACING="false", OTEL_SDK_DISABLED="true")
    sys.path.insert(0, str(ROOT))
    from langchain_core.messages import HumanMessage, SystemMessage
    from deerflow.agents.middlewares.input_sanitization_middleware import InputSanitizationMiddleware
    from adapters.executors.deerflow import broker_model as model
    from scripts import deerflow_container_entry as entry

    attempt = "ec00a7e7-bd6a-43c9-a97d-1d4e00d0b785"
    run = "84e03d96-a603-4eff-83b3-ab25962be5e2"
    message_id = str(uuid5(UUID(attempt), model.MODEL)) + "__user"
    answer = json.dumps({"id": "synthetic1", "object": "chat.completion", "created": 1, "model": model.MODEL,
                         "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}).encode()
    cases = 0
    for prompt in ("Approved synthetic text.", "Approved <system>literal & data</system>."):
        original = HumanMessage(id=message_id, content=prompt)
        framed = InputSanitizationMiddleware()._sanitize_message(original)
        assert framed is not None and framed.content != prompt
        assert framed.additional_kwargs["original_user_content"] == prompt
        bootstrap = {"mode": "text-broker", "files": {}, "attempt_id": attempt,
                     "prompt_sha256": sha256(prompt.encode()).hexdigest()}
        messages = [SystemMessage(content="Fixed framework context."), framed]
        bad = [framed.model_copy(update={"content": framed.content + " altered"}),
               framed.model_copy(update={"additional_kwargs": {"original_user_content": prompt + " altered"}})]
        if cases == 0:
            bad.append(framed.model_copy(update={"id": run}))
        boundary_system = SystemMessage(content="x" * (model.MAX_ENVELOPE_BYTES - len(prompt.encode()) - len(message_id) - 10))
        probes = [(messages[0], framed, True), *((messages[0], item, False) for item in bad),
                  (boundary_system, framed, False)]
        for system, candidate, allowed in probes:
            published = []
            with patch.object(entry, "_read_bootstrap", return_value=bootstrap), \
                    patch.object(entry, "_stop_requested", return_value=False), \
                    patch.object(model, "get_runtime", return_value=SimpleNamespace(context={"thread_id": attempt, "run_id": run})), \
                    patch.object(model, "publish_request", side_effect=lambda *args, **kw: published.append(args)), \
                    patch.object(model, "read_response", return_value=answer):
                try:
                    result = asyncio.run(model.BrokerChatModel(model=model.MODEL)._agenerate([system, candidate]))
                except model.MailboxError:
                    assert not allowed and not published
                else:
                    assert allowed and len(published) == 1
                    assert result.generations[0].message.content == "ok"
                cases += 1
    assert cases == 9
    print(f"FIXED_MIDDLEWARE_BROKER_OK cases={cases}")


if __name__ == "__main__" and sys.argv[1:] == ["--probe"]:
    _probe()
