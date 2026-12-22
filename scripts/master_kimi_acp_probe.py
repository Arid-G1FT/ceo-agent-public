"""Negotiate ACP v1 with a clean Kimi CLI home. No session, prompt or model call."""
import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path

from acp import Client, PROTOCOL_VERSION, spawn_agent_process
from acp.schema import ClientCapabilities, Implementation


async def main():
    class ProbeClient(Client):
        pass

    root = Path(__file__).resolve().parents[1]
    work = Path(tempfile.mkdtemp(dir=root / ".tools", prefix="kimi-acp-handshake-"))
    cli = shutil.which("kimi")
    if not cli:
        raise RuntimeError("Kimi CLI unavailable")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT") if k in os.environ}
    env.update(KIMI_CODE_HOME=str(work), USERPROFILE=str(work), HOME=str(work),
               APPDATA=str(work), LOCALAPPDATA=str(work), TEMP=str(work), TMP=str(work))
    async with spawn_agent_process(ProbeClient(), cli, "acp", cwd=work, env=env) as (conn, _):
        result = await asyncio.wait_for(conn.initialize(
            protocol_version=PROTOCOL_VERSION, client_capabilities=ClientCapabilities(),
            client_info=Implementation(name="deerflow", title="DeerFlow", version="0.1.0")), timeout=20)
        assert result.protocol_version == PROTOCOL_VERSION
        print(json.dumps({"command": [cli, "acp"], "method": "initialize", "protocol_version": result.protocol_version,
                          "agent": result.agent_info.name if result.agent_info else None,
                          "version": result.agent_info.version if result.agent_info else None,
                          "sessions_created": 0, "model_prompts": 0}))


if __name__ == "__main__":
    asyncio.run(main())
