"""Exercise the actual pinned model SDK with a synthetic transport and ledgers."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]


def test_pinned_deerflow_model_budget(tmp_path):
    python = ROOT / ".tools/deerflow-ec3f3d4/backend/.venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    names = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PYTHONUTF8")
    env = {name: os.environ[name] for name in names if name in os.environ}
    env.update(USERPROFILE=str(tmp_path), HOME=str(tmp_path), PYTHON_DOTENV_DISABLED="1")
    subprocess.run([str(python), "-B", str(Path(__file__).resolve())], cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    import httpx
    import openai
    from deerflow.config.app_config import AppConfig
    from deerflow.models.factory import create_chat_model
    from adapters.executors.deerflow.metered_deepseek import MeteredChatDeepSeek
    from adapters.executors.kimi_code import provider

    class BudgetCases(unittest.TestCase):
        def setUp(self):
            directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
            data = directory / "data"
            data.mkdir()
            self.ledger = data / "real-usage-ledger.json"
            self.history = data / "real-parallel-usage-ledger.json"
            self.enterContext(patch.object(provider, "ROOT", directory))
            self.enterContext(patch.dict(os.environ, {
                "CEO_AGENT_LEDGER": str(self.ledger), "CEO_DEERFLOW_DEEPSEEK_LIVE": "1",
                "CEO_DEERFLOW_ATTEMPT_ID": str(uuid4()), "CEO_AGENT_MAX_REQUESTS": "80",
                "CEO_AGENT_MAX_TOKENS": "120000", "DEEPSEEK_API_KEY": "test-placeholder",
                "PYTHON_DOTENV_DISABLED": "1", "LANGSMITH_TRACING": "false",
                "LANGCHAIN_TRACING_V2": "false", "OTEL_SDK_DISABLED": "true",
            }))
            for path, count, total in ((self.ledger, 48, 53870), (self.history, 12, 13515)):
                path.write_text(json.dumps({"request_count": count, "total_tokens": total,
                    "records": [], "reserved_tokens": 0, "cash_cost_cny": 0}), encoding="utf-8")
            self.rounds = 0
            self.usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
            self.response_id = str(uuid4())
            self.response_model = "deepseek-v4-pro"

            def respond(request):
                request_content = json.loads(request.content)
                self.assertFalse(request_content.get("stream"))
                self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
                actual = provider.load_ledger()
                self.assertEqual(actual["request_count"], 49 + self.rounds)
                self.assertGreaterEqual(actual["reserved_tokens"],
                                        len(request.content) + request_content["max_tokens"])
                self.assertEqual(actual["records"][-1]["status"], "RESERVED")
                self.rounds += 1
                if isinstance(self.usage, Exception):
                    raise self.usage
                body = {"id": self.response_id, "object": "chat.completion",
                        "created": 1, "model": self.response_model,
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                                     "finish_reason": "stop"}]}
                if self.usage is not None:
                    body["usage"] = self.usage
                return httpx.Response(200, stream=httpx.ByteStream(json.dumps(body).encode()),
                                      headers={"Content-Type": "application/json"})

            async def async_respond(_transport, request):
                return respond(request)

            self.enterContext(patch.object(httpx.HTTPTransport, "handle_request",
                                           lambda _transport, request: respond(request)))
            self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", async_respond))
            profile = {"name": "metered", "model": "deepseek-v4-pro", "max_tokens": 32,
                       "api_base": "https://api.deepseek.com",
                       "use": "adapters.executors.deerflow.metered_deepseek:MeteredChatDeepSeek"}
            app = AppConfig.model_validate({"models": [profile],
                    "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider", "allow_host_bash": False}})
            self.model = create_chat_model(app_config=app, attach_tracing=False)
            self.assertIsInstance(self.model, MeteredChatDeepSeek)
            self.addCleanup(self.model.http_client.close)
            self.addCleanup(lambda: asyncio.run(self.model.http_async_client.aclose()))

        def test_sync_async_and_stream_fallback_each_reserve_and_settle_once(self):
            async def async_stream():
                return "".join([chunk.content async for chunk in self.model.astream("async stream")])

            self.assertEqual(self.model.invoke("sync").content, "ok")
            self.assertEqual(asyncio.run(self.model.ainvoke("async")).content, "ok")
            self.assertEqual("".join(chunk.content for chunk in self.model.stream("stream")), "ok")
            self.assertEqual(asyncio.run(async_stream()), "ok")
            self.assertEqual(self.model.root_client.max_retries, 0)
            self.assertEqual(self.model.root_async_client.max_retries, 0)
            actual = provider.load_ledger()
            self.assertEqual((self.rounds, actual["request_count"], actual["total_tokens"],
                              actual["reserved_tokens"]), (4, 52, 53918, 0))
            for row in actual["records"]:
                self.assertEqual(row["reconciliation_status"], "SETTLED")
                self.assertEqual(row["attempt_id"], os.environ["CEO_DEERFLOW_ATTEMPT_ID"])
                self.assertEqual(row["tokens"], 12)

        def test_reported_model_can_differ_and_untrusted_metadata_is_not_persisted(self):
            self.response_model = "deepseek-v4-flash"
            self.model.invoke("record service metadata")
            row = provider.load_ledger()["records"][-1]
            self.assertEqual((row["model"], row["response_model"], row["provider_response_id"]),
                             ("deepseek-v4-pro", "deepseek-v4-flash", self.response_id))
            self.assertEqual((row["tokens"], row["reconciliation_status"]), (12, "SETTLED"))
            self.response_model = "sk-synthetic-placeholder-untrusted"
            self.response_id = "chatcmpl-sk-synthetic-placeholder-untrusted"
            self.model.invoke("suppress sensitive metadata")
            row = provider.load_ledger()["records"][-1]
            self.assertIsNone(row["response_model"])
            self.assertIsNone(row["provider_response_id"])
            self.assertNotIn("placeholder-untrusted", self.ledger.read_text(encoding="utf-8"))

        def test_missing_or_invalid_usage_holds_reservation_and_blocks_next_request(self):
            self.usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 0}
            with self.assertRaises(Exception):
                self.model.invoke("bad usage")
            row = provider.load_ledger()["records"][-1]
            self.assertEqual(row["reconciliation_status"], "PENDING")
            self.assertIsNone(row["tokens"])
            with self.assertRaises(Exception):
                self.model.invoke("blocked")
            self.assertEqual(self.rounds, 1)

        def test_network_failure_is_not_retried_and_keeps_reservation(self):
            self.usage = httpx.ReadError("synthetic disconnect")
            with self.assertRaises(openai.APIConnectionError):
                asyncio.run(self.model.ainvoke("disconnect"))
            row = provider.load_ledger()["records"][-1]
            self.assertEqual((self.rounds, row["reconciliation_status"]), (1, "PENDING"))

        def test_enforces_authorization_and_aggregate_limits_before_transport(self):
            for variable, value in (("CEO_DEERFLOW_DEEPSEEK_LIVE", "0"),
                                    ("CEO_AGENT_MAX_REQUESTS", "60"),
                                    ("CEO_AGENT_MAX_TOKENS", "67500"),
                                    ("CEO_AGENT_LEDGER", str(self.ledger.parent / "empty.json"))):
                with self.subTest(variable=variable), patch.dict(os.environ, {variable: value}):
                    with self.assertRaises(Exception):
                        self.model.invoke("blocked")
            self.assertEqual(self.rounds, 0)
            self.assertEqual(provider.load_ledger()["request_count"], 48)

    unittest.main(verbosity=2)
