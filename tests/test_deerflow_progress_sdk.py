"""Verify the actual SDK wire projection and the public filename mapping without contacting a provider."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_real_sdk_projection_and_present_files_mapping(tmp_path):
    home = tmp_path / "deerflow-progress-offline" / "home"
    home.mkdir(parents=True)
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if key in os.environ}
    env.update(PYTHONPATH=str(ROOT), DEER_FLOW_HOME=str(home), HOME=str(home), USERPROFILE=str(home),
               APPDATA=str(home), LOCALAPPDATA=str(home), TEMP=str(tmp_path), TMP=str(tmp_path),
               DEEPSEEK_API_KEY="offline-sdk-test-only", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    python = ROOT / ".tools/deerflow-ec3f3d4/backend/.venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    proc = subprocess.run([str(python), "-B", str(Path(__file__).resolve())], env=env, cwd=ROOT, capture_output=True,
                          encoding="utf-8", timeout=25)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == {"public_schemas": 2, "local_names_mapped": 2, "network_requests": 0}


if __name__ == "__main__":
    import hashlib
    from unittest.mock import patch
    from langchain_core.messages import HumanMessage, SystemMessage
    from deerflow.utils.messages import ORIGINAL_USER_CONTENT_KEY
    from scripts.deerflow_progress_contract import NAMES, PREFIX, TASK, schemas
    from scripts.deerflow_progress_model import PublicProgressDeepSeek

    wire = TASK + "\nCreate and present each approved output file:\nfixture-local-only"
    os.environ["CEO_PROGRESS_WIRE_SHA256"] = hashlib.sha256(wire.encode()).hexdigest()
    with patch("socket.socket.connect", side_effect=AssertionError("offline test must never open a connection")):
        model = PublicProgressDeepSeek(model="deepseek-v4-pro", api_base="https://api.deepseek.com", max_tokens=1600)
        injected = HumanMessage("fixture-local-only", additional_kwargs={"hide_from_ui": True})
        approved = HumanMessage("fixture-local-only wrapper", additional_kwargs={ORIGINAL_USER_CONTENT_KEY: wire})
        payload = model._get_request_payload([SystemMessage("fixture-local-only"), injected, approved], tools=schemas())
        assert payload["messages"][1]["content"] == TASK and "fixture-local-only" not in json.dumps(payload)
        result = model._create_chat_result({"id": "sdk-test", "model": "deepseek-v4-pro",
                 "choices": [{"index": 0, "message": {"role": "assistant", "content": "", "tool_calls": [
                     {"id": "call_test", "type": "function", "function": {"name": "present_files",
                      "arguments": json.dumps({"filepaths": NAMES})}}]}, "finish_reason": "tool_calls"}]})
        assert result.generations[0].message.tool_calls[0]["args"] == {"filepaths": [PREFIX + n for n in NAMES]}
        print(json.dumps({"public_schemas": len(payload["tools"]), "local_names_mapped": len(NAMES), "network_requests": 0}))
