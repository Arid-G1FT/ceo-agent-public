"""Run the packaged DSH Web host and real Kernel with fresh loopback-only state."""

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PLUGIN = ROOT / "dsh-plugin" / "ceo-agent"


def configured_dsh_root(value):
    if not value:
        raise ValueError("Specify --dsh-root or CEO_AGENT_DSH_ROOT before starting this probe")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("DSH installation root must be an absolute path")
    try:
        path = path.resolve(strict=True)
    except OSError:
        raise ValueError("Configured DSH installation root does not exist") from None
    if not (path / "DeepSeek Harness.exe").is_file() or not (path / "resources" / "app.asar").is_file():
        raise ValueError("Configured DSH installation does not contain the executable and app.asar")
    return path


def request(opener, address, route, body=None):
    data = None if body is None else json.dumps(body).encode()
    with opener.open(Request(address + route, data, {"Content-Type": "application/json"}), timeout=5) as response:
        return json.loads(response.read())


def seed_kernel(opener, address, state):
    from services.control_plane.store import Store

    project_id = request(opener, address, "/api/v1/projects", {
        "title": "DSH 本机卡片验收", "goal": "核对审批、决策和交付产物的原生展示",
        "constraints": ["使用隔离合成记录"], "expected_deliverables": ["本机验收记录"],
    })["project_id"]
    request(opener, address, f"/api/v2/host/projects/{project_id}/plan", {
        "nodes": [dict(key="lead", parent=None, title="协调", profile="project_manager", mission="安排展示", reason="验收"),
                  dict(key="worker", parent="lead", title="验证", profile="workflow_worker", mission="检查结果", reason="验收")],
        "tasks": [dict(key="card", node="worker", title="检查卡片", description="核对审批、决策和交付状态", dependencies=[])],
    })
    request(opener, address, "/api/v1/decisions", {
        "project_id": project_id, "requested_action": {"type": "CARD_FIXTURE"}, "reason": "待机主查阅合成记录",
    })
    artifact = state / "artifacts" / "本机验收记录.txt"
    artifact.parent.mkdir(exist_ok=True)
    content = "DSH 卡片验收夹具。未经人工抽验。\n".encode()
    artifact.write_bytes(content)
    Store().insert("artifacts", {"artifact_id": "dsh-card-fixture", "project_id": project_id,
                                "name": artifact.name, "sha256": hashlib.sha256(content).hexdigest(),
                                "storage_path": str(artifact), "content_type": "text/plain"})
    return project_id


def setup_profile(state, probe, open_ui):
    profile = state / "dsh-home" / "profiles" / "web"
    staged = profile / "node_modules" / "dsh-ceo-agent"
    staged.mkdir(parents=True)
    manifest = json.loads((PLUGIN / "package.json").read_text(encoding="utf-8"))
    for name in ["package.json", *manifest["files"]]:
        source = PLUGIN / name
        if source.is_dir():
            shutil.copytree(source, staged / source.name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copyfile(source, staged / name)
    (profile / "package.json").write_text(json.dumps({"private": True, "dsh": {"profile": {
        "bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app", "dsh-ceo-agent"],
    }}}), encoding="utf-8")
    staged_probe = profile / probe.name
    shutil.copyfile(probe, staged_probe)
    disabled = ["deepseek-account", "llm-deepseek-account", "llm-deepseek", "llm-pi-ai", "session-title-llm",
                "web-deepseek-api", "session-telemetry-otel", "desktop-product-telemetry", "product-analytics"]
    changes = [{"id": name, "disabled": True} for name in disabled]
    changes.append({"id": "web-runtime", "config": {"openBrowser": open_ui, "printUrl": False, "surfaceContext": True}})
    changes.append({"insert": [{"id": "ceo-agent-card-probe", "name": f"./{staged_probe.name}"}]})
    (profile / "cordis.patch.yml").write_text(json.dumps(changes), encoding="utf-8")
    return staged_probe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh-root", default=os.environ.get("CEO_AGENT_DSH_ROOT"),
                        help="Explicit absolute DSH desktop installation directory")
    parser.add_argument("--hold-seconds", type=int, default=240)
    parser.add_argument("--open-ui", action="store_true", help="Use the official DSH browser handoff")
    args = parser.parse_args()
    try:
        dsh_root = configured_dsh_root(args.dsh_root)
    except ValueError as error:
        parser.error(str(error))
    state_root = ROOT / ".tools" / "cloud01-dsh-cards"
    state_root.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="check-", dir=state_root))
    inherited = {key: value for key, value in os.environ.items() if key.lower() in {"path", "systemroot", "windir"}}
    os.environ.clear()
    os.environ.update(inherited)
    for name in ("home", "appdata", "localappdata", "temp", "workspace"):
        (state / name).mkdir()
    os.environ.update(HOME=str(state / "home"), USERPROFILE=str(state / "home"), APPDATA=str(state / "appdata"),
                      LOCALAPPDATA=str(state / "localappdata"), AGENTS_HOME=str(state / "agents"),
                      DSH_HOME=str(state / "dsh-home"), TEMP=str(state / "temp"), TMP=str(state / "temp"),
                      PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONNOUSERSITE="1", DSH_TELEMETRY_DISABLED="1",
                      CEO_AGENT_DB=str(state / "kernel.sqlite3"), CEO_AGENT_DB_BACKEND="sqlite",
                      CEO_AGENT_ARTIFACTS=str(state / "artifacts"), CEO_AGENT_LEDGER=str(state / "provider-ledger.json"),
                      CEO_AGENT_HOME=str(ROOT), CEO_AGENT_PYTHON=sys.executable, CEO_AGENT_SCHEDULER_INTERVAL="60")
    from services.control_plane.main import create_app
    from services.control_plane.store import Store
    from uvicorn import Config, Server

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        address = f"http://127.0.0.1:{port}"
        os.environ["CEO_AGENT_BASE_URL"] = address
        db = Store()
        db.insert("settings", {"setting_id": "execution", "enabled": False})
        server = Server(Config(create_app(), access_log=False))
        kernel = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        kernel.start()
        try:
            until = time.monotonic() + 15
            while not server.started and kernel.is_alive() and time.monotonic() < until:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Local Kernel did not start")
            opener = build_opener(ProxyHandler({}))
            project_id = seed_kernel(opener, address, state)
            builtin = dsh_root / "resources" / "app.asar" / "dsh" / "node_modules" / "@deepseek-ai"
            probe = setup_profile(state, ROOT / "scripts" / "verify_dsh_cloud_cards.mjs", args.open_ui)
            env = dict(os.environ, ELECTRON_RUN_AS_NODE="1", DSH_VERIFY_BUILTIN=str(builtin),
                       DSH_VERIFY_STATE=str(state), DSH_VERIFY_PROJECT=project_id)
            command = [str(dsh_root / "DeepSeek Harness.exe"), "--expose-internals", "--import", probe.as_uri(),
                       str(builtin / "dsh-desktop-host" / "lib" / "cli.js"), "web", "--host", "127.0.0.1",
                       "--port", "0"]
            if not args.open_ui:
                command.append("--no-open")
            log = state / "dsh.log"
            print(json.dumps({"command": command, "state": str(state), "kernel": address}, ensure_ascii=False), flush=True)
            with log.open("wb") as output:
                process = subprocess.Popen(command, env=env, cwd=state / "workspace", stdout=output,
                                           stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    start = time.monotonic()
                    result = state / "native-result.json"
                    while process.poll() is None and time.monotonic() - start < 45:
                        if result.is_file():
                            receipt = json.loads(result.read_text(encoding="utf-8"))
                            assert receipt["events"].count("tool/call") == receipt["events"].count("tool/result") == 3
                            assert "assistant/message" not in receipt["events"]
                            assert not (state / "provider-ledger.json").exists()
                            try:
                                with opener.open(receipt["dsh"], timeout=5):
                                    raise RuntimeError("DSH root unexpectedly allowed an unauthenticated request")
                            except HTTPError as error:
                                if error.code != 401:
                                    raise
                            print(json.dumps(dict(unauthenticated_root_status=401, **receipt), ensure_ascii=False), flush=True)
                            limit = time.monotonic() + args.hold_seconds
                            while process.poll() is None and time.monotonic() < limit and not (state / "stop").exists():
                                time.sleep(0.3)
                            return
                        time.sleep(0.2)
                    raise RuntimeError(log.read_text(encoding="utf-8", errors="replace"))
                finally:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=10)
        finally:
            server.should_exit = True
            kernel.join(timeout=10)


if __name__ == "__main__":
    main()
