"""Offline acceptance fixture loaded by the real DeerFlow graph's async model node."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult


CHILD = """import socket, sys
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind(("127.0.0.1", 0))
    print(listener.getsockname()[1], flush=True)
    sys.stdin.buffer.read(1)
"""


def _record(path, **fields):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(fields), encoding="utf-8")
    temporary.replace(path)


class CancellationWaitModel(BaseChatModel):
    model: str

    @property
    def _llm_type(self):
        return "local-cancellation-wait-fixture"

    def bind_tools(self, tools, **kwargs):
        if tools:
            raise ValueError("The cancellation fixture is configured without native tools.")
        return self

    def _generate(self, *args, **kwargs):
        raise RuntimeError("The cancellation fixture requires an async model node.")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        receipt_dir = Path(os.environ["DEER_FLOW_HOME"])
        child = subprocess.Popen([sys.executable, "-I", "-S", "-c", CHILD], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cancelled = False
        try:
            port = int(child.stdout.readline())
            _record(receipt_dir / "waiting.json", child_pid=child.pid, port=port)
            async with asyncio.timeout(55):
                while not (receipt_dir / "release-wait").exists():
                    await asyncio.sleep(0.05)
            (receipt_dir / "late-fixture-output").touch(exist_ok=False)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="SYNTHETIC_LATE_OUTPUT"))])
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            child.stdin.close()
            child.stdout.close()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=4)
                raise RuntimeError("Fixture child required forced termination.")
            finally:
                _record(receipt_dir / "cleanup.json", cancelled=cancelled, child_pid=child.pid,
                        child_exit=child.returncode)
